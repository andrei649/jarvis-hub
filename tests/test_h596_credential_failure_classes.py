"""H596 — keep working when one API key is refused: quota, authentication and transient
failures, each exercised on its own.

A provider can be given several keys, one per account (``ANTHROPIC_API_KEYS``,
``GEMINI_API_KEYS``). The audit's check: exercise quota, authentication and transient
failures separately, and resume safely without duplicate actions or cross-account leaks.

* **quota** — a rate limit (429) rests the key for seconds; an account that is out of
  credit (402, Anthropic's ``billing_error``) rests it for an hour. Either way the next
  key answers the same request.
* **authentication** (401/403) — the refused key rests and the next key answers.
* **transient** (a 5xx, a timeout, a dropped connection) — the provider's trouble, not the
  key's: no key rests and the request is never sent again under another account.

Everything is offline: ``httpx.MockTransport`` and a clock the test moves by hand. The
keys are synthetic canaries.
"""

import json
import sys
from pathlib import Path

import httpx
import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.llm.anthropic import ClaudeBackend
from agents.core.llm.auth_rotation import AuthProfilePool, is_rotatable_status
from agents.core.llm.base import is_backend_failure_reply
from agents.core.llm.gemini import GeminiBackend
from agents.core.llm.gemini_context import GeminiRequestBinding
from agents.core.llm.tool_protocol import ToolSpec

KEY_ONE = "h596-canary-account-one-not-a-real-key"
KEY_TWO = "h596-canary-account-two-not-a-real-key"
KEY_THREE = "h596-canary-account-three-not-a-real-key"
HEADER = {"claude": "x-api-key", "gemini": "x-goog-api-key"}
MODEL = {"claude": "", "gemini": "gemini-2.5-flash"}
KINDS = ("claude", "gemini")
CALLS = ("generate", "tool_turn", "stream")
START = 1000.0
HOUR = 3600
#: Quota: a rate limit, and an account out of credit -> the seconds the key then rests.
QUOTA = {429: 30, 402: HOUR}
#: Authentication: the key is wrong, revoked or not allowed -> the seconds it then rests.
AUTHENTICATION = {401: 30, 403: 30}
KEY_REFUSALS = sorted({**QUOTA, **AUTHENTICATION})
#: Transient: an outage, an overload, a gateway timeout, a read timeout, a failed connection.
TRANSIENT = (500, 502, 503, 504, 529, httpx.ReadTimeout, httpx.ConnectError)
PARTIAL = "partial answer"
ECHO = ToolSpec(
    name="echo",
    description="Echo one value.",
    input_schema={"type": "object", "properties": {"value": {"type": "string"}},
                  "required": ["value"], "additionalProperties": False},
)


def _sse(*events: dict) -> str:
    return "".join("data: " + json.dumps(event) + "\n\n" for event in events)


class _Dropped(httpx.AsyncByteStream):
    """A response body that delivers its first frame and then loses the connection."""

    def __init__(self, first: str) -> None:
        self._first = first.encode()

    async def __aiter__(self):
        yield self._first
        raise httpx.ReadError("synthetic drop")


class _Wire:
    """A provider behind the pool: answers by key and keeps every request it was sent."""

    def __init__(self, kind: str, fail: dict | None = None, *, tool_call: bool = False,
                 drop: bool = False) -> None:
        self.kind, self.fail, self.tool_call, self.drop = kind, dict(fail or {}), tool_call, drop
        self.requests: list[httpx.Request] = []

    @property
    def keys(self) -> list[str]:
        return [request.headers[HEADER[self.kind]] for request in self.requests]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        failure = self.fail.get(request.headers[HEADER[self.kind]])
        if isinstance(failure, int):
            return httpx.Response(failure, json={"error": {"message": "synthetic refusal"}})
        if failure is not None:
            raise failure("synthetic transport failure", request=request)
        return self._claude(request) if self.kind == "claude" else self._gemini(request)

    def _claude(self, request: httpx.Request) -> httpx.Response:
        delta = {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}}
        if json.loads(request.content).get("stream") is True:
            if self.drop:
                delta["delta"]["text"] = PARTIAL
                return httpx.Response(200, stream=_Dropped(_sse(delta)))
            return httpx.Response(200, text=_sse(delta, {"type": "message_stop"}))
        if self.tool_call:
            block = {"type": "tool_use", "id": "toolu_h596", "name": "echo", "input": {"value": "hi"}}
            return httpx.Response(200, json={"content": [block], "stop_reason": "tool_use"})
        return httpx.Response(200, json={"content": [{"type": "text", "text": "hi"}]})

    def _gemini(self, request: httpx.Request) -> httpx.Response:
        part = ({"functionCall": {"name": "echo", "args": {"value": "hi"}}} if self.tool_call
                else {"text": PARTIAL if self.drop else "hi"})
        body = {"candidates": [{"content": {"role": "model", "parts": [part]},
                                "finishReason": "STOP"}]}
        if "streamGenerateContent" not in request.url.path:
            return httpx.Response(200, json=body)
        if self.drop:
            return httpx.Response(200, stream=_Dropped(_sse(body)))
        return httpx.Response(200, text=_sse(body))


@pytest.fixture
async def pooled():
    """Build a backend whose pool holds the canary accounts, over a recording wire."""
    made = []

    async def make(kind, wire, *, keys=(KEY_ONE, KEY_TWO), clock=lambda: START):
        provider = "anthropic" if kind == "claude" else "gemini"
        pool = AuthProfilePool(list(keys), provider, clock=clock)
        backend = (ClaudeBackend if kind == "claude" else GeminiBackend)(api_key="", auth_pool=pool)
        await backend.client.aclose()
        backend.client = httpx.AsyncClient(transport=httpx.MockTransport(wire))
        made.append(backend)
        return backend, pool

    yield make
    for backend in made:
        await backend.client.aclose()


async def _ask(backend, kind: str, call: str, *, on_token=None) -> str:
    if call == "generate":
        return await backend.generate(MODEL[kind], "hello")
    if call == "tool_turn":
        messages = [{"role": "user", "content": "hello"}]
        return (await backend.generate_tool_turn(MODEL[kind], messages, [])).content
    return await backend.generate_stream(MODEL[kind], "hello", on_token=on_token)


def _stream_waits_for_the_next_call(kind: str, call: str) -> bool:
    """Claude's stream does not retry inside the call (tests/test_claude_text_cache.py pins
    it): the refused key rests, and the next call is answered by the other key."""
    return kind == "claude" and call == "stream"


def _names(request: httpx.Request, secret: str) -> bool:
    return (secret in str(request.url) or secret in request.content.decode("utf-8", "replace")
            or any(secret in value for value in request.headers.values()))


async def _the_refused_key_rests_and_the_next_account_answers(pooled, kind, call, status, rest):
    clock = [START]
    wire = _Wire(kind, {KEY_ONE: status})
    backend, pool = await pooled(kind, wire, clock=lambda: clock[0])

    answer = await _ask(backend, kind, call)
    if _stream_waits_for_the_next_call(kind, call):
        assert is_backend_failure_reply(answer) and wire.keys == [KEY_ONE]
        answer = await _ask(backend, kind, call)

    assert answer == "hi"
    assert wire.keys == [KEY_ONE, KEY_TWO]                        # each account asked once
    assert pool.current_key() == KEY_TWO
    refused, answered = wire.requests
    assert not _names(refused, KEY_TWO) and not _names(answered, KEY_ONE)   # one account each
    first, second = pool.status()["profiles"]
    assert (first["healthy"], first["failures"]) == (False, 1)
    assert (second["healthy"], second["failures"]) == (True, 0)   # the other account is not blamed
    clock[0] = START + rest - 1
    assert pool.healthy_count() == 1                              # still resting a second before
    clock[0] = START + rest
    assert pool.healthy_count() == 2                              # eligible again when it ends


# ── which failures are the key's own ─────────────────────────────────────────────

def test_only_the_keys_own_refusals_move_a_request_to_another_account():
    """Fail closed: a request the provider judged invalid (400, 404, 413, 422) or could not
    serve (5xx) is never repeated under a second account."""
    assert {status for status in range(100, 600) if is_rotatable_status(status)} == set(KEY_REFUSALS)


# ── quota ─────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("status", sorted(QUOTA))
@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("kind", KINDS)
async def test_quota_the_limited_key_rests_and_the_next_account_answers(pooled, kind, call, status):
    await _the_refused_key_rests_and_the_next_account_answers(
        pooled, kind, call, status, QUOTA[status])


def test_quota_an_out_of_credit_key_rests_an_hour_and_a_later_shorter_failure_keeps_it():
    clock = [START]
    pool = AuthProfilePool([KEY_ONE, KEY_TWO], "anthropic", clock=lambda: clock[0])
    pool.report_failure(KEY_ONE, status=402)
    clock[0] = START + 600
    pool.report_failure(KEY_ONE)                                  # a call still in flight fails later
    pool.report_failure(KEY_ONE, status=429)
    clock[0] = START + HOUR - 1
    assert pool.healthy_count() == 1
    clock[0] = START + HOUR
    assert pool.healthy_count() == 2


def test_quota_a_failure_reported_without_its_status_keeps_the_short_rest():
    """A caller that does not pass the status (the Gemini context-cache client) keeps the
    exponential rest the pool always had."""
    clock = [START]
    pool = AuthProfilePool([KEY_ONE, KEY_TWO], "gemini", clock=lambda: clock[0])
    pool.report_failure(KEY_ONE)
    clock[0] = START + 29
    assert pool.healthy_count() == 1
    clock[0] = START + 30
    assert pool.healthy_count() == 2


# ── authentication ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("status", sorted(AUTHENTICATION))
@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("kind", KINDS)
async def test_authentication_the_refused_key_rests_and_the_next_account_answers(
        pooled, kind, call, status):
    await _the_refused_key_rests_and_the_next_account_answers(
        pooled, kind, call, status, AUTHENTICATION[status])


# ── transient ─────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("failure", TRANSIENT,
                         ids=lambda f: str(f) if isinstance(f, int) else f.__name__)
@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("kind", KINDS)
async def test_transient_failure_rests_no_key_and_is_not_sent_again(pooled, kind, call, failure):
    wire = _Wire(kind, {KEY_ONE: failure, KEY_TWO: failure})
    backend, pool = await pooled(kind, wire)
    before = pool.status()

    answer = await _ask(backend, kind, call)

    assert is_backend_failure_reply(answer)
    assert wire.keys == [KEY_ONE]                                 # one request, on one account
    assert pool.status() == before and pool.current_key() == KEY_ONE


@pytest.mark.parametrize("kind", KINDS)
async def test_transient_a_stream_that_drops_midway_is_not_replayed_on_another_account(
        pooled, kind):
    wire = _Wire(kind, drop=True)
    backend, pool = await pooled(kind, wire)
    before, shown = pool.status(), []

    answer = await _ask(backend, kind, "stream", on_token=shown.append)

    assert is_backend_failure_reply(answer)
    assert wire.keys == [KEY_ONE]
    assert "".join(shown).count(PARTIAL) <= 1                     # nothing can be shown twice
    assert pool.status() == before


# ── resume ────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", KINDS)
async def test_resume_an_out_of_credit_account_is_skipped_for_its_hour_then_answers_again(
        pooled, kind):
    """Three accounts. The first runs out of credit. While it rests the pool moves past it to
    the others, and once its hour is over it answers again with a clean record."""
    clock = [START]
    wire = _Wire(kind, {KEY_ONE: 402})
    backend, pool = await pooled(kind, wire, keys=(KEY_ONE, KEY_TWO, KEY_THREE),
                                 clock=lambda: clock[0])

    assert await _ask(backend, kind, "generate") == "hi"
    assert wire.keys == [KEY_ONE, KEY_TWO]

    clock[0] = START + 600                                        # the second key is rate limited
    wire.fail = {KEY_ONE: 402, KEY_TWO: 429}
    assert await _ask(backend, kind, "generate") == "hi"
    assert wire.keys[2:] == [KEY_TWO, KEY_THREE]

    clock[0] = START + 1200                                       # then the third; the second rested
    wire.fail = {KEY_ONE: 402, KEY_THREE: 429}
    assert await _ask(backend, kind, "generate") == "hi"
    assert wire.keys[4:] == [KEY_THREE, KEY_TWO]                  # past the first: it rests an hour
    assert wire.keys.count(KEY_ONE) == 1

    clock[0] = START + HOUR                                       # the hour is over, credit added
    wire.fail = {KEY_TWO: 429, KEY_THREE: 429}
    assert await _ask(backend, kind, "generate") == "hi"
    assert wire.keys[6:] == [KEY_TWO, KEY_THREE, KEY_ONE]         # the first account answers again
    first = pool.status()["profiles"][0]
    assert (first["healthy"], first["failures"]) == (True, 0)


@pytest.mark.parametrize("status", KEY_REFUSALS)
@pytest.mark.parametrize("kind", KINDS)
async def test_resume_a_single_refused_key_is_asked_once_and_the_refusal_is_the_answer(
        pooled, kind, status):
    wire = _Wire(kind, {KEY_ONE: status})
    backend, _pool = await pooled(kind, wire, keys=(KEY_ONE,))

    answer = await _ask(backend, kind, "generate")

    assert is_backend_failure_reply(answer) and wire.keys == [KEY_ONE]


# ── no duplicate action ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("status", KEY_REFUSALS)
@pytest.mark.parametrize("kind", KINDS)
async def test_moving_to_the_next_key_resends_the_same_request_and_asks_for_one_tool_call(
        pooled, kind, status):
    wire = _Wire(kind, {KEY_ONE: status}, tool_call=True)
    backend, _pool = await pooled(kind, wire)

    messages = [{"role": "user", "content": "echo hi"}]
    turn = await backend.generate_tool_turn(MODEL[kind], messages, [ECHO])

    assert [call.name for call in turn.tool_calls] == ["echo"]    # one call to run, not one per key
    refused, answered = wire.requests
    assert refused.content == answered.content                    # byte for byte the same request
    assert wire.keys == [KEY_ONE, KEY_TWO]


# ── no cross-account leak ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("status", KEY_REFUSALS)
@pytest.mark.parametrize("call", ("generate", "stream"))
async def test_a_cache_made_under_the_refused_account_is_not_sent_with_the_next_key(
        pooled, call, status):
    wire = _Wire("gemini", {KEY_ONE: status})
    backend, pool = await pooled("gemini", wire)
    held = GeminiRequestBinding(lease=pool.lease(), session_id="h596",
                                cache_name="cachedContents/account-one", cached_prefix_count=1)

    with backend.request_scope(held):
        ask = backend.generate if call == "generate" else backend.generate_stream
        answer = await ask("gemini-2.5-flash", "hello", system="Stable system text.")

    assert answer == "hi" and wire.keys == [KEY_ONE, KEY_TWO]
    refused, answered = (json.loads(request.content) for request in wire.requests)
    assert refused["cachedContent"] == "cachedContents/account-one"
    assert "cachedContent" not in answered                        # account two never sees it
    assert answered["systemInstruction"] == {"parts": [{"text": "Stable system text."}]}


@pytest.mark.parametrize("status", KEY_REFUSALS)
@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("kind", KINDS)
async def test_when_every_account_refuses_each_is_asked_once_and_nothing_shown_names_a_key(
        pooled, kind, call, status):
    wire = _Wire(kind, {KEY_ONE: status, KEY_TWO: status})
    backend, pool = await pooled(kind, wire)

    answer = await _ask(backend, kind, call)
    if _stream_waits_for_the_next_call(kind, call):
        answer = await _ask(backend, kind, call)

    assert is_backend_failure_reply(answer)
    assert wire.keys == [KEY_ONE, KEY_TWO]                        # each account asked once, no loop
    snapshot = pool.status()
    assert snapshot["healthy"] == 0
    for text in (answer, json.dumps(snapshot, ensure_ascii=False)):
        assert KEY_ONE not in text and KEY_TWO not in text
