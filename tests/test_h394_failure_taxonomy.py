"""H394: a failed model call is named once, and the name decides the retry and what is shown.

Every case drives the real ``/chat`` routes, the Telegram turn or the real tool loop of one
booted hub. The providers are in-process fakes behind the clients the adapters really use, so
the shared 429 guard, the egress ledger and the data-handling gate run for every request. Only
the waiting is faked: a wait moves the guard's clock on instead of passing time.
"""
import json
import logging
import random
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from agents.core import failure_surface
from agents.core.llm import provider_errors, quota, turn_retry
from agents.core.llm.base import CONTENT_REFUSED_REPLY
from agents.core.llm.egress import llm_async_client
from agents.core.llm.openrouter import OpenRouterBackend
from agents.core.llm.provider_errors import ProviderFailure
from agents.core.llm.turn_retry import TurnRetryState
from tests.test_h362_stream_tool_turns import (  # noqa: F401 - one provider that streams tool rounds
    ANSWER,
    CUT,
    NARRATION,
    OVERLOADED,
    WIRES,
    chat,
    claude_frames,
    sse,
)
from tests.test_h362_stream_tool_turns import FINAL as SPOKEN
from tests.test_h374_provider_chain import (  # noqa: F401 - the booted hub and its providers
    CLAUDE,
    booted,
    claude_reply,
    claude_row,
    claude_stream,
    gemini_reply,
    hub,
    order,
)

MARKER = "sk-live-PROVIDER-WORDS"
ROUTER_MODEL = "vendor/model-one"
DOORS = pytest.mark.parametrize("path", ["/chat", "/chat/stream"])


def said(status, message="no", headers=None, **error):
    """A provider's refusal; its own words always hold the marker that must not travel."""
    return httpx.Response(status, headers=headers, json={"error": {"message": f"{message} {MARKER}", **error}})


def router_reply(text="router answer", finish="stop", **message):
    return httpx.Response(200, json={"choices": [
        {"message": {"role": "assistant", "content": text, **message}, "finish_reason": finish}]})


def in_turn(*answers):
    """The provider answers these, one per request, and the last one from then on."""
    left = list(answers)

    def answer(row):
        item = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(item, Exception):
            raise item
        return item(row) if callable(item) else httpx.Response(
            item.status_code, headers=item.headers, content=item.content)
    return answer


@pytest.fixture
async def rig(hub, monkeypatch):  # noqa: F811
    """The hub with OpenRouter as well; ``waits`` are the seconds a turn waited."""
    clock = SimpleNamespace(ahead=0.0, real=quota.time)
    fake = SimpleNamespace(time=lambda: clock.real.time() + clock.ahead, monotonic=clock.real.monotonic)
    monkeypatch.setattr(quota, "time", fake)
    hub.waits = []

    async def wait(_state, seconds):
        hub.waits.append(seconds)
        clock.ahead += seconds

    monkeypatch.setattr(TurnRetryState, "wait", wait)
    order()                                  # no fallback list: the chosen model is the only one

    async def openrouter(request):
        body = json.loads(request.content)
        hub.sent.append(SimpleNamespace(provider="openrouter", model=body["model"], body=body, stream=False))
        return hub.answers["openrouter"](hub.sent[-1])

    backend = OpenRouterBackend("synthetic", client=llm_async_client(
        "openrouter", base_url="https://openrouter.ai/api/v1", transport=httpx.MockTransport(openrouter)))
    backend.supports_tools = False
    llm = hub.orch.llm_router

    def use(provider):
        """The one cloud model a turn of ``steve`` is routed to."""
        llm._claude_available = provider == "anthropic"
        llm._compatible_backend = backend if provider == "openrouter" else None
        llm._compatible_provider_id = "openrouter" if provider == "openrouter" else ""
        llm._compatible_model = ROUTER_MODEL if provider == "openrouter" else ""

    hub.use = use
    yield hub
    await backend.aclose()


def no_answer(payload):
    """The outbound filter (H069) puts an adapter's fixed failure text in words."""
    return payload["said"].startswith("The model provider") and "there is no answer" in payload["said"]


def why(payload):
    return (payload.get("outcome") or {}).get("failure")


# ── waiting, and asking again ────────────────────────────────────────────────


GOOD = {"anthropic": lambda row: (claude_stream(
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "the answer"}},
            {"type": "message_stop"}) if row.stream else claude_reply("the answer")),
        "gemini": lambda row: gemini_reply("the answer", stream=row.stream),
        "openrouter": lambda row: router_reply("the answer")}


@DOORS
@pytest.mark.parametrize("provider", sorted(GOOD))
async def test_a_429_waits_as_long_as_the_provider_asked_and_the_reader_gets_the_answer(rig, provider, path):
    rig.use(provider)
    rig.answers = {provider: in_turn(said(429, headers={"retry-after": "2"}), GOOD[provider])}
    payload = await rig.ask(path=path)
    assert payload["said"] == "the answer"
    assert len(rig.sent) == 2 and len(rig.waits) == 1 and 2 <= rig.waits[0] <= turn_retry.MAX_WAIT_SECONDS + 0.1
    assert payload["outcome"]["completion"]["kind"] == "answered" and why(payload) is None
    # "Try again after ..." is not said beside the answer the turn waited for.
    assert turn_retry.RATE_NOTICE not in [notice["code"] for notice in payload["notices"]]


@pytest.mark.parametrize("keys", [["synthetic"], ["synthetic", "synthetic-two"]], ids=["one-key", "two-keys"])
@pytest.mark.parametrize("provider", ["anthropic", "openrouter"])
async def test_another_key_is_tried_before_the_turn_waits(rig, monkeypatch, provider, keys):
    from agents.core.llm.auth_rotation import AuthProfilePool

    rig.use(provider)
    llm = rig.orch.llm_router
    backend = llm._claude_backend if provider == "anthropic" else llm._compatible_backend
    monkeypatch.setattr(backend, "auth_pool", AuthProfilePool(keys, provider=provider))
    limit = said(429, headers={"retry-after": "2"})
    rig.answers = {provider: in_turn(*[limit] * len(keys), GOOD[provider])}
    payload = await rig.ask()
    assert payload["said"] == "the answer" and len(rig.sent) == len(keys) + 1 and len(rig.waits) == 1


@pytest.mark.parametrize("failure", [
    said(500), said(503), said(529), said(503, "The model is overloaded."), httpx.ConnectError("no route")],
    ids=["500", "503", "529", "overloaded", "no-connection"])
async def test_a_failure_that_passes_by_itself_is_asked_again(rig, failure):
    rig.use("openrouter")
    rig.answers = {"openrouter": in_turn(failure, GOOD["openrouter"])}
    payload = await rig.ask()
    assert payload["said"] == "the answer" and why(payload) is None
    assert len(rig.sent) == 2 and 1 <= rig.waits[0] <= 3


async def test_a_provider_that_stays_down_is_asked_three_times_and_the_turn_says_so(rig):
    rig.use("openrouter")
    rig.answers = {"openrouter": in_turn(said(503))}
    payload = await rig.ask()
    assert no_answer(payload) and len(rig.sent) == 3 and len(rig.waits) == 2
    assert sum(rig.waits) <= turn_retry.MAX_TOTAL_SECONDS
    failure = why(payload)
    assert failure == {
        "code": "server_error", "source": "provider", "title": "OpenRouter failed on its side",
        "action": "Ask again later, or choose another model.", "provider": "openrouter", "model": ROUTER_MODEL,
        "status": 503, "retryable": True, "retry_after": None, "billing_url": None}


async def test_a_wait_longer_than_a_turn_is_told_and_not_slept_through(rig):
    rig.use("openrouter")
    rig.answers = {"openrouter": in_turn(said(429, headers={"retry-after": "90"}))}
    payload = await rig.ask()
    assert len(rig.sent) == 1 and rig.waits == []
    failure = why(payload)
    assert (failure["code"], failure["retryable"], failure["retry_after"]) == ("rate_limited", True, 90)
    assert "90 seconds" in failure["action"]
    # The next message is held by the shared guard: nothing is sent, and the wait is named again.
    payload = await rig.ask()
    assert len(rig.sent) == 1 and why(payload)["code"] == "rate_limited" and 0 < why(payload)["retry_after"] <= 90


async def test_a_limit_without_a_time_is_not_hammered(rig):
    rig.use("openrouter")
    rig.answers = {"openrouter": in_turn(said(429))}
    assert why(await rig.ask())["code"] == "rate_limited"
    assert len(rig.sent) == 1 and rig.waits == []


@DOORS
async def test_nothing_is_asked_again_once_a_part_of_the_answer_was_shown(rig, path):
    """The stream breaks after its first words: a second request would be paid for, and its
    answer would follow half of another one."""
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield (b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":'
                   b'"The first words of a long answer, "}}\n\n')
            raise httpx.ReadError("cut " + MARKER)

    rig.use("anthropic")
    rig.answers = {"anthropic": lambda row: (httpx.Response(200, stream=Broken()) if row.stream
                                             else httpx.Response(504))}
    payload = await rig.ask(path=path)
    assert len(rig.sent) == 1 and rig.waits == []
    assert why(payload)["code"] == "idle_timeout" and MARKER not in json.dumps(payload)


async def test_a_tool_loop_asks_the_failed_round_again_and_runs_no_tool_twice(rig):
    effect = []
    rig.use("anthropic")
    rig.tools(effect)
    rig.answers = {"anthropic": in_turn(claude_reply(call=("call-1", "stamp")), said(529), said(503),
                                        claude_reply("stamped once"))}
    payload = await rig.ask()
    assert payload["said"] == "stamped once" and effect == ["stamp"]
    assert len(rig.sent) == 4 and len(rig.waits) == 2 and why(payload) is None


async def test_with_a_fallback_list_the_next_model_is_asked_without_waiting(rig):
    order(claude_row())
    rig.answers = {"anthropic": in_turn(said(529), GOOD["anthropic"])}
    payload = await rig.ask()
    assert payload["said"] == "the answer" and rig.waits == []
    assert [row.model for row in rig.sent] == [CLAUDE, claude_row()["model"]]


async def test_every_new_request_passes_the_owners_rules_again(rig, monkeypatch):
    """The owner withdraws a permission while the turn waits: the second request is not sent."""
    from agents.core.llm.data_handling import DataHandlingRefused

    rig.use("anthropic")
    rig.answers = {"anthropic": in_turn(said(503), GOOD["anthropic"])}
    llm, allowed = rig.orch.llm_router, rig.orch.llm_router.check_data_handling

    def check(*args, **kwargs):
        if rig.waits:
            raise DataHandlingRefused("withdrawn")
        return allowed(*args, **kwargs)

    monkeypatch.setattr(llm, "check_data_handling", check)
    payload = await rig.ask()
    assert len(rig.sent) == 1 and len(rig.waits) == 1
    assert (why(payload)["code"], why(payload)["source"]) == ("not_sent", "gateway")


# ── the failures that another request cannot help ────────────────────────────


FINAL = [
    ("openrouter", said(402, "Insufficient credits"), "billing", "https://openrouter.ai/settings/credits"),
    ("openrouter", said(403, "This request requires more credits"), "billing",
     "https://openrouter.ai/settings/credits"),
    ("openrouter", said(429, "You exceeded your current quota", code="insufficient_quota"), "billing",
     "https://openrouter.ai/settings/credits"),
    ("anthropic", said(400, "Your credit balance is too low to access the Anthropic API."), "billing",
     "https://platform.claude.com/spending/billing"),
    ("anthropic", said(401), "auth", None),
    ("gemini", said(400, "bad key", details=[{"reason": "API_KEY_INVALID"}]), "auth", None),
    ("anthropic", said(400, "prompt is too long: 210000 tokens > 200000 maximum"), "context_overflow", None),
    ("openrouter", said(400, "This endpoint's maximum context length is 8192 tokens."), "context_overflow", None),
    ("anthropic", said(413, "Request exceeds the maximum size"), "context_overflow", None),
    ("openrouter", said(400, "filtered", code="content_policy_violation"), "content_policy", None),
    ("openrouter", said(403, "Your input was flagged by moderation"), "content_policy", None),
    ("openrouter", said(404, "The model `vendor/model-one` does not exist"), "model_not_found", None),
    ("openrouter", said(422, "temperature must be a number"), "rejected", None),
    ("openrouter", httpx.ReadTimeout("quiet"), "idle_timeout", None),
    ("openrouter", said(524), "idle_timeout", None),
]


@pytest.mark.parametrize(("path", "provider", "answer", "code", "page"),
                         [(("/chat", "/chat/stream")[number % 2], *row) for number, row in enumerate(FINAL)],
                         ids=[f"{row[0]}-{row[2]}-{number}" for number, row in enumerate(FINAL)])
async def test_a_failure_that_stays_is_asked_once_and_named(rig, caplog, path, provider, answer, code, page):
    rig.use(provider)
    rig.answers = {provider: in_turn(answer)}
    with caplog.at_level(logging.DEBUG):
        payload = await rig.ask(path=path)
    assert len(rig.sent) == 1 and rig.waits == []
    failure = why(payload)
    assert (failure["code"], failure["source"], failure["provider"]) == (code, "provider", provider)
    assert failure["billing_url"] == page and failure["retryable"] is (code == "idle_timeout")
    assert failure["title"] and failure["action"]
    assert no_answer(payload)
    # The provider's own words can repeat a key or the message: they are neither sent nor logged.
    assert MARKER not in json.dumps(payload)
    assert MARKER not in "\n".join(record.getMessage() for record in caplog.records if
                                   "OpenRouter refused the request" not in record.getMessage())


REFUSALS = [
    ("openrouter", lambda row: router_reply("", finish="content_filter")),
    ("openrouter", lambda row: router_reply(None, refusal="I cannot " + MARKER)),
    ("anthropic", lambda row: (claude_stream(
        {"type": "message_delta", "delta": {"stop_reason": "refusal"}}, {"type": "message_stop"}) if row.stream
        else httpx.Response(200, json={"content": [], "stop_reason": "refusal"}))),
    ("gemini", lambda row: (
        lambda body: httpx.Response(200, text=f"data: {json.dumps(body)}\n\n") if row.stream
        else httpx.Response(200, json=body))({"promptFeedback": {"blockReason": "SAFETY"}})),
]


@pytest.mark.parametrize(("path", "tools"), [("/chat", False), ("/chat/stream", False), ("/chat", True)],
                         ids=["whole", "stream", "tools"])
@pytest.mark.parametrize(("provider", "answer"), REFUSALS, ids=["filter", "refusal", "anthropic", "gemini"])
async def test_a_message_a_provider_declines_is_a_refusal_and_not_an_empty_answer(rig, provider, answer, tools, path):
    rig.use(provider)
    if tools:
        rig.tools([])
        if provider == "openrouter":
            rig.orch.llm_router._compatible_backend.supports_tools = True
    rig.answers = {provider: answer}
    payload = await rig.ask(path=path)
    assert payload["said"] == CONTENT_REFUSED_REPLY
    assert len(rig.sent) == 1 and rig.waits == [] and MARKER not in json.dumps(payload)
    assert (why(payload)["code"], why(payload)["retryable"]) == ("content_policy", False)


@pytest.mark.parametrize(("error", "code", "sends"), [
    ({"code": 429, "message": "slow"}, "rate_limited", 1),
    ({"code": 502, "message": "Provider returned error"}, "server_error", 3),
    ({"message": "context_length_exceeded"}, "context_overflow", 1)])
async def test_a_failure_reported_inside_a_200_answer_is_named_too(rig, error, code, sends):
    rig.use("openrouter")
    rig.answers = {"openrouter": lambda row: httpx.Response(200, json={"error": error})}
    payload = await rig.ask()
    assert why(payload)["code"] == code and len(rig.sent) == sends


async def test_a_claude_stream_that_reports_overload_before_any_text_is_asked_again(rig):
    rig.use("anthropic")
    rig.answers = {"anthropic": in_turn(
        lambda row: claude_stream({"type": "error", "error": {"type": "overloaded_error", "message": MARKER}}),
        GOOD["anthropic"])}
    payload = await rig.ask(path="/chat/stream")
    assert payload["said"] == "the answer" and len(rig.sent) == 2 and why(payload) is None


def frames(*rows, done=True):
    body = "".join(f"data: {json.dumps(row)}\n\n" for row in rows) + "data: [DONE]\n\n" * done
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)


@pytest.mark.parametrize(("answer", "code", "said_so"), [
    (frames({"choices": [{"delta": {}, "finish_reason": "content_filter"}]}), "content_policy", True),
    (frames({"choices": [{"delta": {"refusal": "I cannot " + MARKER}}]}), "content_policy", True),
    (frames({"choices": [{"delta": {"content": "<think>first"}}]}, done=False), "idle_timeout", False),
    (frames({"error": {"code": 402, "message": MARKER}}), "billing", False)],
    ids=["filter", "refusal", "cut-off", "no-credit"])
async def test_a_deepinfra_stream_names_how_it_ended(rig, answer, code, said_so):
    """The one built-in provider of this dialect whose /chat/stream turns are really streamed."""
    from agents.core.llm.deepinfra import DeepInfraBackend

    sent = []
    backend = DeepInfraBackend("synthetic", client=llm_async_client(
        "deepinfra", base_url="https://api.deepinfra.com/v1/openai",
        transport=httpx.MockTransport(lambda request: sent.append(request) or answer)))
    backend.supports_tools = False
    rig.use(None)
    llm = rig.orch.llm_router
    llm._compatible_backend, llm._compatible_provider_id, llm._compatible_model = backend, "deepinfra", "vendor/one"
    try:
        payload = await rig.ask(path="/chat/stream")
    finally:
        await backend.aclose()
    assert (why(payload)["code"], why(payload)["provider"], len(sent)) == (code, "deepinfra", 1)
    assert (payload["said"] == CONTENT_REFUSED_REPLY) is said_so and MARKER not in json.dumps(payload)


async def test_a_responses_stream_that_is_cut_off_is_named():
    from agents.core.llm.responses import ResponsesBackend

    backend = ResponsesBackend("synthetic", transport=httpx.MockTransport(
        lambda request: frames({"type": "response.output_text.delta", "delta": "The first"}, done=False)))
    try:
        with provider_errors.provider_failure_scope() as failures:
            await backend.generate_stream("gpt-4.1", "hello")
    finally:
        await backend.aclose()
    assert [failure.kind for failure in failures] == ["idle_timeout"]


async def test_the_merge_of_several_answers_is_asked_again_too(rig, monkeypatch):
    """Jarvis restates steve's answer in a call of its own; its provider is overloaded once."""
    from tests.test_h374_shared_turns import ASK, ask_telegram

    llm = rig.orch.llm_router
    monkeypatch.setattr(llm, "select_backend", lambda *a, **kw: (llm._claude_backend, CLAUDE, "cloud-claude"))
    rig.answers = {"anthropic": in_turn(claude_reply("four"), said(529), claude_reply("It is four."))}
    payload = await ask_telegram(rig, ASK)
    assert payload["said"] == "It is four." and len(rig.sent) == 3 and len(rig.waits) == 1


@pytest.mark.parametrize("body", [{"choices": [{"message": None}]}, {"choices": [None]}, []])
async def test_an_answer_of_a_strange_shape_is_the_providers_failure(rig, body):
    rig.use("openrouter")
    rig.answers = {"openrouter": lambda row: httpx.Response(200, json=body)}
    failure = why(await rig.ask())
    assert (failure["code"], failure["source"], failure["provider"]) == ("error", "provider", "openrouter")


async def test_a_fault_in_nerva_is_not_blamed_on_the_provider(rig, monkeypatch):
    rig.use("openrouter")
    rig.answers = {"openrouter": GOOD["openrouter"]}

    def broken(*args, **kwargs):
        raise TypeError("a slip in the hub")

    monkeypatch.setattr(OpenRouterBackend, "_finalize_cloud", staticmethod(broken))
    failure = why(await rig.ask())
    assert (failure["code"], failure["source"], failure["provider"]) == ("internal", "gateway", None)
    assert len(rig.sent) == 1 and rig.waits == [] and failure["retryable"] is False


# ── where it is shown ────────────────────────────────────────────────────────


async def test_a_guest_learns_the_kind_but_not_the_owners_services(rig, monkeypatch):
    # The hub's own guard, which puts a guest on the guests' conversation (H435).
    monkeypatch.setattr(rig.web.app, "dependency_overrides", {})
    rig.use(None)
    rig.orch.llm_router._cloud_available = False
    rig.answers = {"lm-studio": 503}
    payload = await rig.ask(headers={"X-User-Token": "guest-value"}, session_id=None)
    assert why(payload) == {
        "code": "server_error", "source": "local", "title": "The model provider failed on its side",
        "action": "Look at the server's own window or log, then ask again.", "provider": None, "model": None,
        "status": None, "retryable": True, "retry_after": None, "billing_url": None}


async def test_the_owners_telegram_reply_says_what_happened_and_what_helps(rig):
    from agents.core.commands import Principal
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal

    rig.answers = {"lm-studio": 503}                     # the default agent runs on this machine
    for admin, told in ((True, True), (False, False)):
        token = bind_turn_principal(Principal(channel="telegram", sender="someone", admin=admin))
        try:
            reply = str(await rig.orch._channel_turn("What is two plus two?", "telegram", observe_only=False))
        finally:
            reset_turn_principal(token)
        assert ("ℹ LM Studio failed on its side. Look at the server's own window" in reply) is told
        assert MARKER not in reply


async def test_the_terminal_says_it_on_stderr_and_a_script_gets_a_failed_exit(rig):
    from tests.test_nerva_cli import _FakeHub, _run

    rig.use("openrouter")
    rig.answers = {"openrouter": in_turn(said(402))}
    answered = await rig.ask()
    for argv, exit_code, printed in ((["chat", "hello"], 0, answered["said"] + "\n"), (["chat", "-z", "hello"], 1, "")):
        code, out, err, _ = _run(argv, hub=_FakeHub({"POST /chat": answered}))
        assert (code, out) == (exit_code, printed)
        assert "The account at OpenRouter has no credit left" in err and "openrouter.ai/settings/credits" in err


@pytest.mark.parametrize(("status", "sends"), [(400, 1), (402, 1), (429, 1), (503, 3), (529, 3)])
async def test_the_cloud_plugin_repeats_only_what_passes_by_itself(monkeypatch, status, sends):
    from agents.core import resilience
    from agents.core.plugins.cloud_llm import CloudLLMPlugin

    sent = []
    plugin = CloudLLMPlugin(anthropic_key="synthetic")

    async def post(url, **kwargs):
        sent.append(url)
        return httpx.Response(status, json={"error": MARKER}, request=httpx.Request("POST", url))

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(plugin.client, "post", post)
    monkeypatch.setattr(resilience, "asyncio", SimpleNamespace(sleep=no_wait, TimeoutError=TimeoutError))
    monkeypatch.setattr(resilience, "_circuit_breakers", {})
    try:
        assert await plugin.generate("hi", agent_id="jarvis") == "[Cloud LLM error: provider request failed]"
    finally:
        await plugin.close()
    assert len(sent) == sends


# ── the one object that holds the limits ─────────────────────────────────────


def test_the_waits_grow_with_jitter_and_stop_at_every_limit():
    failure = ProviderFailure("openrouter", "m", 503, "server_error")
    seen = set()
    for seed in range(200):
        state = TurnRetryState(rng=random.Random(seed))
        first, second = state.next_delay(failure), state.next_delay(failure)
        assert 1 <= first <= 3 and 1 <= second <= min(10, first * 3) and state.next_delay(failure) is None
        seen.add(round(first, 6))
    assert len(seen) > 150                                # many clients do not come back together
    state = TurnRetryState(rng=random.Random(1))
    for _ in range(50):                                   # a long tool loop: each round may repair itself
        if state.next_delay(failure) is None:
            break
        state.answered(failure)
    assert state.waited <= turn_retry.MAX_TOTAL_SECONDS
    late = TurnRetryState(wall_seconds=1.5)
    assert late.next_delay(failure) is None               # a wait never uses up the turn's own time


@pytest.mark.parametrize("failure", [
    ProviderFailure("lm-studio", "m", 503, "server_error"),
    ProviderFailure("openrouter", "m", None, "unreachable"),
    ProviderFailure("openrouter", "m", 429, "rate_limited"),
    ProviderFailure("openrouter", "m", 429, "rate_limited", retry_in=float(turn_retry.MAX_WAIT_SECONDS + 1)),
    *(ProviderFailure("openrouter", "m", None, kind, unsent=True) for kind in provider_errors.FAILURE_KINDS
      if kind not in turn_retry.RETRIES)], ids=lambda failure: f"{failure.provider}-{failure.kind}")
def test_what_is_never_asked_again(failure):
    assert TurnRetryState().next_delay(failure) is None


def test_every_kind_has_its_words_and_no_code_is_unknown_to_a_client():
    romanian = (Path(__file__).parents[1] / "frontend/src/turn-failure.tsx").read_text(encoding="utf-8")
    assert not [code for code in failure_surface.CODES if f"\n  {code}: ['" not in romanian]
    assert set(failure_surface.CODES) == {*provider_errors.FAILURE_KINDS, "deadline", "no_model"}
    for kind in failure_surface.CODES:
        for provider in ("openrouter", "lm-studio", "custom:mine", "never-heard-of"):
            record = failure_surface.error_surface(ProviderFailure(provider, "m", None, kind))
            assert record["title"] and record["action"].endswith(".") and record["source"] in failure_surface.SOURCES
            assert "{" not in failure_surface.failure_line(record)
    assert failure_surface.failure_line({"title": 3}) == failure_surface.failure_line(None) == ""



# ── a tool round that is shown while the model writes it (H362) ──────────────


@pytest.fixture
def waits(monkeypatch):
    seconds = []

    async def wait(_state, delay):
        seconds.append(delay)

    monkeypatch.setattr(TurnRetryState, "wait", wait)
    order()
    return seconds


PASSING = {"anthropic": "overloaded", "gemini": "overloaded", "openrouter": "server_error", "xai": "server_error"}


@pytest.mark.parametrize("name", PASSING)
async def test_a_streamed_tool_round_is_asked_again_while_nothing_of_it_was_shown(chat, waits, name):  # noqa: F811
    chat.on(name, lambda request: sse([OVERLOADED[name]]), (ANSWER,))
    end = await chat.ask()
    assert end["text"] == SPOKEN == chat.text() and why(end) is None
    assert len(chat.sent) == 2 and len(waits) == 1


@pytest.mark.parametrize("name", PASSING)
async def test_a_streamed_tool_round_whose_words_were_shown_is_not_asked_again(chat, waits, name):  # noqa: F811
    begun = list(claude_frames(NARRATION))[:4] if name == "anthropic" else [
        frame for frame in WIRES[name][1](NARRATION) if frame != "[DONE]" and "response.completed" not in str(frame)
        and "finishReason" not in str(frame) and "'finish_reason': 'stop'" not in str(frame)]
    chat.on(name, lambda request: sse([*begun, OVERLOADED[name]]))
    end = await chat.ask()
    assert len(chat.sent) == 1 and waits == [] and chat.text().startswith("I will look")
    assert why(end)["code"] == PASSING[name]


@pytest.mark.parametrize("name", CUT)
async def test_a_streamed_tool_round_that_ends_without_its_end_is_named_as_cut_off(chat, waits, name):  # noqa: F811
    chat.on(name, lambda request: sse(CUT[name]()))
    assert why(await chat.ask())["code"] == "idle_timeout" and waits == []


DECLINED = {
    "openrouter": [{"choices": [{"index": 0, "delta": {"refusal": f"I will not {MARKER}"}}]},
                   {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}, "[DONE]"],
    "deepinfra": [{"choices": [{"index": 0, "delta": {}, "finish_reason": "content_filter"}]}, "[DONE]"],
    "gemini": [{"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}}],
    "openai-responses": [{"type": "response.incomplete", "response": {
        "status": "incomplete", "incomplete_details": {"reason": "content_filter"}}}],
    "anthropic": [frame | {"delta": {"stop_reason": "refusal"}} if frame["type"] == "message_delta" else frame
                  for frame in claude_frames(())],
}


@pytest.mark.parametrize("name", DECLINED)
async def test_a_message_declined_in_a_streamed_tool_round_is_a_refusal(chat, waits, name):  # noqa: F811
    chat.on(name, lambda request: sse(DECLINED[name]))
    end = await chat.ask()
    assert why(end)["code"] == "content_policy" and len(chat.sent) == 1 and waits == []
    assert end["text"] and MARKER not in json.dumps(chat.events)
