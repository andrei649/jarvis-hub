"""H415: the effort a local model is asked for is one it has, and silence is not a full window.

A real ``HybridRouter`` detects a loopback model server that behaves as LM Studio documents
(``GET /api/v1/models`` with ``capabilities.reasoning.allowed_options``; a level the model does
not have is a 400), and the turns go through the real ``/chat`` routes.
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from agents.core import settings_db
from agents.core.llm import reasoning_effort
from agents.core.llm.base import OllamaBackend
from agents.core.llm.hybrid_router import HybridRouter
from agents.core.llm.provider_errors import provider_failure_scope
from agents.core.llm.reasoning_effort import LADDER, ReasoningEffortRefused, lmstudio_effort
from agents.core.llm.request_context import job_reasoning_scope
from tests.test_h374_provider_chain import booted, hub  # noqa: F401 - the booted hub

MODELS = {"two-levels": ["low", "high"], "switch": ["off", "on"], "always-on": ["on"],
          "all": ["off", "low", "medium", "high"], "plain": None, "never": ["off"]}
WIRE = {"off": "none", "on": "medium"}
MARKER = "SERVER-WORDS"
DOORS = pytest.mark.parametrize("path", ["/chat", "/chat/stream"])


class ModelServer:
    """LM Studio's routes, and Ollama's one, on loopback."""

    def __init__(self):
        self.asked, self.answer, self.strict = [], None, True
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, body, status=200):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/v1/models":
                    return self.send({"data": [{"id": name} for name in MODELS]})
                if self.path == "/api/v1/models":
                    return self.send({"models": [
                        {"type": "llm", "key": name, "loaded_instances": [{"id": name}, {"id": f"{name}:2"}],
                         "capabilities": {} if levels is None else {
                             "reasoning": {"allowed_options": levels, "default": levels[-1]}}}
                        for name, levels in MODELS.items()]})
                return self.send({}, 404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.asked.append(body)
                level = body.get("reasoning_effort")
                allowed = [WIRE.get(word, word) for word in MODELS.get(body["model"].split(":")[0]) or []]
                if level is not None and (not outer.strict or level not in allowed):
                    return self.send({"error": f"reasoning_effort {level} is not supported {MARKER}"}, 400)
                if outer.answer is not None:
                    return outer.answer(self, body)
                return outer.reply(self, body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()

    @staticmethod
    def reply(handler, body, text="the answer"):
        if "messages" not in body or handler.path == "/api/chat":
            return handler.send({"message": {"content": text}, "response": text, "done": True, "done_reason": "stop"})
        if body.get("stream"):
            frame = {"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]}
            return handler.send(f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n".encode())
        return handler.send({"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})

    def efforts(self):
        return [body.get("reasoning_effort") for body in self.asked]


@pytest.fixture(scope="module")
def server():
    it = ModelServer()
    yield it
    it.httpd.shutdown()
    it.httpd.server_close()


@pytest.fixture
async def rig(hub, server, monkeypatch):  # noqa: F811
    """The hub, answering with the model its router really detected on the loopback server."""
    monkeypatch.setenv("JARVIS_LM_STUDIO_URL", server.url)
    monkeypatch.setenv("JARVIS_OLLAMA_URL", "http://127.0.0.1:9")
    server.asked.clear()
    server.answer, server.strict = None, True
    routers = []

    async def run_on(model, **settings):
        """Detect again, as after a change in Settings, and answer with *model*."""
        for category, values in settings.items():
            settings_db.put_category(category, values)
        router = HybridRouter()
        await router.detect()
        routers.append(router)
        assert router._backend_name == "lm-studio"
        llm = hub.orch.llm_router
        llm._backend, llm._backend_name, llm._local_model = router._backend, "lm-studio", model
        router._backend.supports_tools = False
        hub.orch.load_runtime_settings()
        llm._local_model = model
        return router._backend

    hub.run_on, hub.server = run_on, server
    hub.say = lambda path="/chat", **extra: hub.ask(agent="jarvis", path=path, **extra)
    yield hub
    for router in routers:
        await router.aclose()
    reasoning_effort.forget_lmstudio_options()


def why(payload):
    return (payload.get("outcome") or {}).get("failure")


# ── the effort, in the model's own words ─────────────────────────────────────


EFFORTS = [
    ("max", "two-levels", "high"), ("medium", "two-levels", "low"), ("xhigh", "all", "high"),
    ("medium", "all", "medium"), ("none", "all", "none"), ("low", "switch", "medium"), ("none", "switch", "none"),
    ("high", "switch:2", "medium"), ("max", "plain", None), ("", "two-levels", None),
    # The general setting is a wish: a model that cannot think that little is asked as before.
    ("none", "always-on", None), ("minimal", "two-levels", None)]


@pytest.mark.parametrize(("path", "setting", "model", "sent"), [
    (("/chat", "/chat/stream")[number % 2], *row) for number, row in enumerate(EFFORTS)])
async def test_lm_studio_gets_the_loaded_models_own_effort_word(rig, setting, model, sent, path):
    await rig.run_on(model, llm={"reasoning_effort": setting})
    assert (await rig.say(path))["said"] == "the answer"
    assert rig.server.efforts() == [sent] and rig.server.asked[0]["model"] == model


@DOORS
async def test_an_effort_chosen_for_a_message_is_kept_to_or_refused(rig, path):
    await rig.run_on("two-levels", llm={"reasoning_effort": "max"})
    assert (await rig.say(path, reasoning="low"))["said"] == "the answer"
    refused = await rig.say(path, reasoning="none")
    assert "cannot keep to the reasoning effort" in refused["said"]
    assert rig.server.efforts() == ["low"]                         # nothing was sent for the second
    await rig.run_on("never")
    refused = await rig.say(path, reasoning="high")                # a model that cannot think at all
    assert "cannot keep to the reasoning effort" in refused["said"] and len(rig.server.asked) == 1


@pytest.mark.parametrize("call", ["generate", "generate_stream", "generate_tool_turn"])
async def test_a_jobs_pin_is_kept_to_or_nothing_is_sent(rig, call):
    backend = await rig.run_on("two-levels")
    prompt = ([{"role": "user", "content": "hi"}], []) if call == "generate_tool_turn" else ("hi",)
    with job_reasoning_scope("xhigh"):
        await getattr(backend, call)("two-levels", *prompt)
    assert rig.server.efforts() == ["high"]
    for pin, model in (("minimal", "two-levels"), ("none", "always-on"), ("high", "plain")):
        with job_reasoning_scope(pin), pytest.raises(ReasoningEffortRefused):
            await getattr(backend, call)(model, *prompt)
    assert len(rig.server.asked) == 1


@DOORS
async def test_a_level_the_server_refuses_after_all_is_left_out_once_and_a_chosen_one_is_not(rig, path):
    await rig.run_on("two-levels", llm={"reasoning_effort": "high"})
    rig.server.strict = False                                       # it now refuses every level
    assert (await rig.say(path))["said"] == "the answer"
    assert (await rig.say(path))["said"] == "the answer"            # not refused again on every message
    assert rig.server.efforts() == ["high", None, None]
    await rig.run_on("two-levels")
    refused = await rig.say(path, reasoning="low")
    assert "cannot keep to the reasoning effort" in refused["said"] and MARKER not in json.dumps(refused)
    assert rig.server.efforts()[3:] == ["low"]


def test_a_stronger_wish_never_gets_a_weaker_level_and_a_strange_list_says_nothing():
    base = "http://127.0.0.1:1"
    words = ["off", "on", "low", "medium", "high"]
    try:
        for mask in range(1, 32):
            options = [word for bit, word in enumerate(words) if mask >> bit & 1]
            reasoning_effort.declare_lmstudio_options(base, [
                {"key": "m", "capabilities": {"reasoning": {"allowed_options": options}}}])
            sent = [lmstudio_effort(base + "/", "m", level)[0] for level in LADDER]
            assert {value for value in sent if value} <= {WIRE.get(word, word) for word in options}
            ranks = [LADDER.index(value) for value in sent if value]
            assert ranks == sorted(ranks)
        for odd in (None, 7, "models", [None, 7, {}, {"key": 3}], [{"key": "m", "capabilities": "yes"}],
                    [{"key": "m", "capabilities": {"reasoning": {"allowed_options": {"high": 1}}}}],
                    [{"key": "m", "capabilities": {"reasoning": {"allowed_options": ["ultra", 4]}}}],
                    [{"key": "m", "capabilities": {"reasoning": {"allowed_options": [level]}}}
                     for level in ("low", "high")]):
            reasoning_effort.declare_lmstudio_options(base, odd)
            assert lmstudio_effort(base, "m", "high") == (None, "undeclared")
    finally:
        reasoning_effort.forget_lmstudio_options()


# ── silence, and a window that is full ───────────────────────────────────────


def cut_off(handler, body):
    """The model thinks, and the connection ends before it answers: a proxy's idle limit."""
    handler.send_response(200)
    handler.end_headers()
    if body.get("stream"):
        handler.wfile.write(b'data: {"choices":[{"delta":{"reasoning_content":"PRIVATE THINKING"}}]}\n\n')


def cut_off_in_tags(handler, body):
    """The same, from a model whose thinking stands inside its text."""
    handler.send_response(200)
    handler.end_headers()
    handler.wfile.write(b'data: {"choices":[{"delta":{"content":"<think>PRIVATE THINKING"}}]}\n\n')


def silent(handler, body):
    handler.send_response(200)
    handler.end_headers()
    if body.get("stream"):
        handler.wfile.write(b'data: {"choices":[{"delta":{"reasoning_content":"PRIVATE THINKING"}}]}\n\n')
        handler.wfile.flush()
    time.sleep(1.5)


def full_window(handler, body):
    handler.send({"error": "Trying to keep the first 9000 tokens when context the overflows. However, the model is "
                           f"loaded with context length of only 4096 tokens, which is not enough. {MARKER}"}, 400)


def full_window_in_the_stream(handler, body):
    handler.send(b'event: error\ndata: {"error":{"message":"The number of tokens to keep from the initial prompt '
                 b'is greater than the context length ' + MARKER.encode() + b' n_ctx"}}\n\n')


@pytest.mark.parametrize(("path", "answer", "code"), [
    ("/chat/stream", cut_off, "idle_timeout"), ("/chat/stream", cut_off_in_tags, "idle_timeout"),
    ("/chat/stream", silent, "idle_timeout"),
    ("/chat", lambda handler, body: handler.send({"error": "gateway timeout"}, 504), "idle_timeout"),
    ("/chat", full_window, "context_overflow"), ("/chat/stream", full_window, "context_overflow"),
    ("/chat/stream", full_window_in_the_stream, "context_overflow")],
    ids=["cut-off", "cut-off-in-tags", "silent", "proxy-504", "full", "full-stream", "full-in-stream"])
async def test_a_silent_model_and_a_full_window_are_two_different_failures(rig, path, answer, code):
    backend = await rig.run_on("plain", agents={"agent_timeout_seconds": 1})
    backend.client.timeout = httpx.Timeout(5, read=0.2)
    rig.server.answer = answer
    payload = await rig.say(path)
    failure = why(payload)
    assert (failure["code"], failure["source"], failure["model"]) == (code, "local", "plain")
    assert len(rig.server.asked) == 1                              # neither is asked a second time
    whole = json.dumps(payload)
    assert "PRIVATE THINKING" not in whole and MARKER not in whole and "Start LM Studio" not in whole
    idle, full = "1. Ask for less thinking (/reasoning low). 2. Give it more time", "1. Shorten the conversation"
    mine, other = (idle, full) if code == "idle_timeout" else (full, idle)
    for text in (payload["said"], failure["action"]):
        assert mine in text and other not in text


async def test_a_server_that_is_down_is_still_said_to_be_down(rig):
    backend = await rig.run_on("plain")
    backend.client.base_url = "http://127.0.0.1:9"
    payload = await rig.say()
    assert "I can't reach the local LM Studio model" in payload["said"] and why(payload)["code"] == "unreachable"


@DOORS
async def test_a_model_that_thinks_longer_than_the_client_waits_is_not_cut_off_mid_thought(rig, path):
    """The turn's own time limit is the one that counts: the client's shorter wait gives way."""
    backend = await rig.run_on("plain", agents={"agent_timeout_seconds": 20})
    backend.client.timeout = httpx.Timeout(5, read=0.1)

    def slow(handler, body):
        time.sleep(0.4)
        ModelServer.reply(handler, body)

    rig.server.answer = slow
    assert (await rig.say(path))["said"] == "the answer"


async def test_an_ollama_round_with_tools_gets_the_same_time_and_the_same_names(rig):
    from agents.core.llm.turn_retry import answer_retries

    backend = OllamaBackend(rig.server.url, trust_env=False)
    backend.client.timeout = httpx.Timeout(5, read=0.1)
    ask = lambda: backend.generate_tool_turn("plain", [{"role": "user", "content": "hi"}], [])  # noqa: E731

    def slow(handler, body):
        time.sleep(0.3)
        ModelServer.reply(handler, body)

    rig.server.answer = slow
    try:
        with answer_retries(20):
            assert (await ask()).content == "the answer"
        with provider_failure_scope() as failures:
            assert "stopped answering before it finished" in (await ask()).content
            rig.server.answer = lambda handler, body: handler.send(b'{"response": "<think>PRIVATE"}\n')
            assert "stopped answering before it finished" in await backend.generate_stream("plain", "hi")
        rig.server.answer = lambda handler, body: handler.send(
            {"error": "input length exceeds the context length"}, 500)
        with provider_failure_scope(failures):
            assert "/compress" in (await ask()).content
    finally:
        await backend.aclose()
    assert [failure.kind for failure in failures] == ["idle_timeout", "idle_timeout", "context_overflow"]
