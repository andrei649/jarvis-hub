"""H370: a daily limit holds for requests that run at the same time, and the day's total is what
the providers counted and charged.

The rig is the one of ``test_h374_provider_chain``: the real app and orchestrator, whose adapters
reach in-process providers. ``Anthropic`` keeps its own counters and writes its own invoice, so
no figure of Nerva's is compared with itself.
"""
import asyncio
import contextlib
import json
import subprocess
import sys

import httpx
import pytest

from agents.core import cost_tracker, settings_db
from agents.core.autonomy.approval_judge import _CompatibleJudgeBackend
from agents.core.llm import cloud_ledger, cloud_spend
from agents.core.llm.data_handling import DataHandlingRefused
from agents.core.llm.egress import llm_async_client
from agents.core.llm.gemini_cache import ContextCache
from agents.core.llm.openrouter import OpenRouterBackend
from agents.core.llm.vlm import VLMBackend
from tests import test_h277_video_analysis as video
from tests import test_h374_provider_chain as chain
from tests.test_h363_cached_rate import RECORD, REPORT, Anthropic
from tests.test_h374_provider_chain import CLAUDE, GEMINI, gemini_reply, local_reply, notices

hub, booted = chain.hub, chain.booted
video_rig = pytest.fixture(name="video_rig")(video.rig.__wrapped__)
SPEND, CHECK = "/api/llm/daily-spend", "/api/llm/daily-spend/check"
PATHS = pytest.mark.parametrize("path", ["/chat", "/chat/stream"])


def limit(usd):
    settings_db.put_category("llm", {"daily_cost_cap_usd": usd})


def row_of(provider="anthropic", day=None):
    rows = [row for row in cloud_ledger.day_report(day or cost_tracker._today())["rows"] if row["provider"] == provider]
    return rows[0] if len(rows) == 1 else rows


@pytest.fixture
def claude(hub, monkeypatch):  # noqa: F811
    """The provider, with the real ledgers behind the hub, and a local model that can answer too."""
    monkeypatch.setattr(cost_tracker, "record", RECORD)
    monkeypatch.setattr(cost_tracker, "daily_report", REPORT)
    cost_tracker.reset()
    hub.answers.update({"anthropic": Anthropic(), "lm-studio": lambda row: local_reply(stream=row.stream)})
    yield hub.answers["anthropic"]
    cost_tracker.reset()


@pytest.fixture
def held(hub, claude):  # noqa: F811
    """Requests to the provider wait until ``held.go`` is set."""
    class Held:
        arrived, go = asyncio.Event(), asyncio.Event()

    async def answer(row):
        Held.arrived.set()
        await Held.go.wait()
        return claude(row)

    Held.arrived, Held.go = asyncio.Event(), asyncio.Event()
    hub.answers["anthropic"] = answer
    return Held


async def page(hub, method, path, **kwargs):  # noqa: F811
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app, client=("127.0.0.1", 43133)),
                                 base_url="http://127.0.0.1:8080") as http:
        return await http.request(method, path, headers={
            "X-Admin-Token": "owner-value", "Origin": "http://127.0.0.1:8080", "Sec-Fetch-Site": "same-origin"}, **kwargs)


async def another_chat(hub):  # noqa: F811
    sid = await hub.orch.memory.new_session("second")
    await hub.orch.memory.add_turn(sid, "user", "earlier")
    return sid


def same_as_the_provider(row, claude):
    assert (row["input_tokens"], row["output_tokens"]) == (
        sum(c["input_tokens"] + c["cache_read_input_tokens"] + c["cache_creation_input_tokens"] for c in claude.counters),
        sum(c["output_tokens"] for c in claude.counters))
    assert row["cache_read_tokens"] == sum(c["cache_read_input_tokens"] for c in claude.counters)
    assert row["cache_write_tokens"] == sum(c["cache_creation_input_tokens"] for c in claude.counters)
    assert row["cost_usd"] == pytest.approx(claude.invoice(), abs=1e-7)
    assert (row["confirmed_requests"], row["unconfirmed_requests"], row["unconfirmed_usd"]) == (len(claude.counters), 0, 0)


# ── the limit ────────────────────────────────────────────────────────────────────

@PATHS
async def test_two_turns_at_the_same_time_cannot_both_pass_the_limit(hub, claude, held, path):
    first = asyncio.create_task(hub.ask(path=path))
    await held.arrived.wait()
    most = row_of()["unconfirmed_usd"]
    assert most > 0 and row_of()["unconfirmed_requests"] == 1
    limit(most * 1.5)                         # room for either of them, not for both
    second = await hub.ask(path=path, session_id=await another_chat(hub))
    assert [name for name, _model in hub.wires()].count("anthropic") == 1
    assert "daily cloud limit" in notices(second)
    shown = (await page(hub, "GET", SPEND)).json()
    assert shown["today_set_aside_usd"] == pytest.approx(most, abs=1e-6) and shown["today_unconfirmed_requests"] == 1
    held.go.set()
    assert (await first)["said"] == "paid answer"
    # What was set aside and not used is free again, and the day is what the provider's counters come to.
    same_as_the_provider(row_of(), claude)
    shown = (await page(hub, "GET", SPEND)).json()
    assert shown["today_usd"] == pytest.approx(claude.invoice(), abs=1e-6) and not shown["cap_reached"]
    assert (await hub.ask(path=path))["said"] == "paid answer"
    same_as_the_provider(row_of(), claude)


async def test_a_request_that_does_not_fit_is_refused_before_it_is_sent_and_the_next_turn_stays_local(hub, claude, held):
    first = asyncio.create_task(hub.ask())
    await held.arrived.wait()
    most = row_of()["unconfirmed_usd"]
    held.go.set()
    await first
    limit(claude.invoice() + most / 2)        # not reached, and too little for one more
    hub.sent.clear()
    refused = await hub.ask()
    assert "anthropic" not in dict(hub.wires())
    for said in (refused["said"], notices(refused)):
        assert "could cost up to $" in said and "Raise the limit in Settings" in said, refused
    assert (await page(hub, "GET", SPEND)).json()["today_usd"] == pytest.approx(claude.invoice(), abs=1e-6)
    # Routing knows now, so the local model is asked at once instead of after another refusal.
    assert (await hub.ask())["said"] == "local answer" and "anthropic" not in dict(hub.wires())
    assert "less than the smallest request that did not fit today" in cloud_spend.blocked(hub.orch.llm_router)
    # That says nothing about a smaller request somebody asks for by name.
    assert await hub.clients[0].generate(CLAUDE, "hello", max_tokens=16) == "paid answer"
    limit(claude.invoice() + most * 3)
    assert (await hub.ask())["said"] == "paid answer"


@PATHS
async def test_a_stopped_turn_keeps_its_whole_amount_also_after_a_restart(hub, claude, held, path):
    turn = asyncio.create_task(hub.ask(path=path))
    await held.arrived.wait()
    most = row_of()["unconfirmed_usd"]
    turn.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await turn
    cloud_ledger._ready.clear()
    cost_tracker.reset()
    assert (row_of()["unconfirmed_usd"], row_of()["unconfirmed_requests"]) == (pytest.approx(most), 1)
    limit(most * 0.9)
    hub.sent.clear()
    held.go.set()
    assert "is set aside for requests that are running or whose cost is not confirmed" in notices(await hub.ask())
    assert "anthropic" not in dict(hub.wires())


async def test_a_second_process_sees_the_amount_that_is_set_aside(hub, claude, held, tmp_path):
    first = asyncio.create_task(hub.ask())
    await held.arrived.wait()
    most = row_of()["unconfirmed_usd"]
    limit(most * 1.2)
    code = """
import asyncio, sys, httpx
from pathlib import Path
from agents.core import cost_tracker, settings_db
settings_db.DB_PATH = Path(sys.argv[1])
from agents.core.llm import cloud_ledger
from agents.core.llm.anthropic import ClaudeBackend
from agents.core.llm.data_handling import DataHandlingRefused
from agents.core.llm.egress import llm_async_client
cloud_ledger.set_path(sys.argv[2])
cost_tracker._today = lambda: sys.argv[3]
backend = ClaudeBackend("synthetic", model="claude-sonnet-4-6")
sent = []
backend.client = llm_async_client("anthropic", transport=httpx.MockTransport(lambda r: sent.append(1) or httpx.Response(500)))
async def main():
    from agents.core.llm.data_handling import physical_request_scope
    try:
        with physical_request_scope(lambda: None):
            await backend.generate("claude-sonnet-4-6", "hello", max_tokens=int(sys.argv[4]))
    except DataHandlingRefused as exc:
        print("refused", exc)
    print("sent", len(sent))
asyncio.run(main())
"""
    ran = await asyncio.to_thread(subprocess.run, [
        sys.executable, "-c", code, str(settings_db.DB_PATH), str(cloud_ledger._path()), cost_tracker._today(),
        "4096"], capture_output=True, text=True, timeout=120)
    held.go.set()
    await first
    assert "refused This request could cost up to" in ran.stdout and "sent 0" in ran.stdout, ran.stdout + ran.stderr


async def test_a_model_without_a_known_price_is_refused_under_a_limit_and_named(tmp_path):
    settings_db.init_db(force=True)
    served = []

    def answer(request):
        served.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}],
                                         "usage": {"prompt_tokens": 5, "completion_tokens": 1}})

    judge = _CompatibleJudgeBackend("https://judge.example/v1", "synthetic", 5.0)
    judge.client = llm_async_client("openai-compatible", base_url="https://judge.example/v1",
                                    transport=httpx.MockTransport(answer))
    limit(5)
    with pytest.raises(DataHandlingRefused, match="nobodys-model has no known price"):
        await judge.generate("nobodys-model", "is this safe?")
    assert served == [] and row_of("openai-compatible") == []
    # Without a limit it may go. It is shown as unpriced, and a limit set later that day holds.
    limit(0)
    assert await judge.generate("nobodys-model", "is this safe?") == "hi"
    assert row_of("openai-compatible")["unpriced_requests"] == 1
    limit(5)
    with pytest.raises(DataHandlingRefused, match="no known price"):
        await judge.generate("gpt-5-mini", "is this safe?")
    assert len(served) == 1
    await judge.aclose()


async def test_an_unreadable_ledger_holds_only_a_limited_day(hub, claude):
    await hub.ask()
    cloud_ledger._path().write_bytes(b"not a database" * 100)
    for name in ("-wal", "-shm"):
        cloud_ledger._path().with_name(cloud_ledger._path().name + name).unlink(missing_ok=True)
    assert (await page(hub, "GET", SPEND)).status_code == 503
    assert (await hub.ask())["said"] == "paid answer"
    limit(5)
    hub.sent.clear()
    assert "Cannot verify daily cloud spending" in notices(await hub.ask())
    assert "anthropic" not in dict(hub.wires())


async def test_a_request_that_ends_after_midnight_belongs_to_the_day_it_was_sent(hub, claude, held, monkeypatch):
    clock = ["2030-02-01"]
    monkeypatch.setattr(cost_tracker, "_today", lambda: clock[0])
    turn = asyncio.create_task(hub.ask())
    await held.arrived.wait()
    limit(row_of()["unconfirmed_usd"] * 1.2)
    clock[0] = "2030-02-02"
    assert cloud_ledger.standing()["counted_usd"] == 0
    held.go.set()
    await turn
    same_as_the_provider(row_of(day="2030-02-01"), claude)
    assert row_of() == []


# ── what the provider counted ────────────────────────────────────────────────────

@PATHS
async def test_every_round_of_a_tool_loop_is_one_request_at_the_providers_own_counts(hub, claude, path):
    hub.tools([])
    claude.calls = ["a", "b", "c"]
    await hub.ask(path=path)
    assert row_of()["requests"] == 4 and row_of()["cache_read_tokens"] > 0
    same_as_the_provider(row_of(), claude)


@PATHS
async def test_a_request_the_provider_refused_costs_nothing(hub, claude, path):
    hub.answers["anthropic"] = 529
    assert (await hub.ask(path=path))["said"] != "paid answer"
    row = row_of()
    assert row["refused_requests"] >= 1
    assert (row["requests"], row["cost_usd"], row["unconfirmed_usd"]) == (0, 0, 0)


async def test_a_request_that_never_left_costs_nothing(hub, claude, monkeypatch):
    """No network: the connection to the provider is refused before a byte of the request."""
    from agents.core import http_client

    monkeypatch.setattr(http_client, "host_is_local", lambda host: False)
    limit(5)
    seen = []

    async def watch(request):
        seen.append(cloud_ledger.standing()["unconfirmed_requests"])

    client = llm_async_client("anthropic", base_url="http://127.0.0.1:9", trust_env=False, timeout=5)
    client.event_hooks["request"].append(watch)
    with pytest.raises(httpx.ConnectError):
        await client.post("/v1/messages", json={"model": CLAUDE, "max_tokens": 100, "messages": []})
    await client.aclose()
    assert seen == [1] and row_of() == [] and cloud_ledger.standing()["counted_usd"] == 0


async def test_a_request_whose_answer_was_lost_on_the_way_is_not_free(hub, claude, monkeypatch):
    """The provider read the request and the connection broke: it may have been billed."""
    from agents.core import http_client

    monkeypatch.setattr(http_client, "host_is_local", lambda host: False)

    async def hang_up(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.close()

    server = await asyncio.start_server(hang_up, "127.0.0.1", 0)
    async with server:
        client = llm_async_client("anthropic", base_url=f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}",
                                  trust_env=False, timeout=5)
        with pytest.raises(httpx.TransportError):
            await client.post("/v1/messages", json={"model": CLAUDE, "max_tokens": 100, "messages": []})
        await client.aclose()
    assert row_of()["unconfirmed_requests"] == 1 and row_of()["unconfirmed_usd"] >= 100 * 15 / 1e6


async def test_cached_input_that_gemini_names_is_paid_at_its_cached_rate(hub, claude):
    hub.answers["gemini"] = lambda row: httpx.Response(200, json={
        "candidates": [{"content": {"parts": [{"text": "gemini answer"}]}, "finishReason": "STOP"}],
        # As Gemini really answers: a counter that is zero is left out.
        "usageMetadata": {"promptTokenCount": 10_000, "cachedContentTokenCount": 8_000,
                          "candidatesTokenCount": 100, "totalTokenCount": 10_100}})
    backend = next(one for one in hub.clients if getattr(one.profile, "id", "") == "gemini")
    assert await backend.generate(GEMINI, "hello") == "gemini answer"
    row = row_of("gemini")
    from agents.core.llm.cost_estimator import price_row
    price = price_row("gemini", GEMINI, 10_000)
    assert (row["input_tokens"], row["cache_read_tokens"], row["output_tokens"]) == (10_000, 8_000, 100)
    assert row["cost_usd"] == pytest.approx(
        (2_000 * price["input"] + 8_000 * price["cached"] + 100 * price["output"]) / 1e6, abs=1e-8)


def _chat_answer(**usage):
    return httpx.Response(200, json={"choices": [{"message": {"content": '{"risk": 1, "why": "ok"}'}}],
                                     "usage": {"prompt_tokens": 1_000, "completion_tokens": 10, **usage}})


async def _judge():
    judge = _CompatibleJudgeBackend("https://api.openai.com/v1", "synthetic", 5.0)
    judge.client = llm_async_client("openai-compatible", base_url="https://api.openai.com/v1",
                                    transport=httpx.MockTransport(lambda request: _chat_answer()))
    await judge.generate("gpt-5-mini", "is this safe?")


async def _image():
    client = llm_async_client("vlm", base_url="https://api.openai.com/v1",
                              transport=httpx.MockTransport(lambda request: _chat_answer()))
    await VLMBackend("https://api.openai.com/v1", "synthetic", client=client).generate_vision(
        "gpt-5-mini", "what is this?", images=[PIXEL])


PIXEL = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5E"
         "rkJggg==")


@pytest.mark.parametrize("call", [_judge, _image])
async def test_a_paid_call_outside_a_chat_turn_is_counted_too(call):
    settings_db.init_db(force=True)
    await call()
    row, = cloud_ledger.day_report(cost_tracker._today())["rows"]
    assert (row["model"], row["confirmed_requests"], row["input_tokens"], row["output_tokens"]) == (
        "gpt-5-mini", 1, 1_000, 10)
    assert row["cost_usd"] == pytest.approx((1_000 * 0.25 + 10 * 2.0) / 1e6)
    # And the same limit holds it.
    limit(0.000001)
    with contextlib.suppress(DataHandlingRefused):      # the image reader answers with its own words
        await call()
    row, = cloud_ledger.day_report(cost_tracker._today())["rows"]
    assert row["requests"] == 1


@pytest.mark.parametrize("name,model", [("openai-responses", "gpt-4.1"), ("xai", "grok-4.6")])
@pytest.mark.parametrize("status", ["completed", "incomplete"])
async def test_an_answer_the_adapter_refuses_to_use_was_paid_for_all_the_same(name, model, status):
    from agents.core.llm.responses import ResponsesBackend
    from agents.core.llm.xai import XAIBackend

    settings_db.init_db(force=True)
    counts = {"input_tokens": 900, "output_tokens": 40, "total_tokens": 940, "input_tokens_details": {"cached_tokens": 600}}
    answer = {"status": status, "model": model, "usage": counts, "output": [
        {"type": "message", "role": "assistant", "status": "completed", "content": [{"type": "output_text", "text": "hi"}]}]}
    backend = {"openai-responses": ResponsesBackend, "xai": XAIBackend}[name](
        "synthetic", transport=httpx.MockTransport(lambda request: httpx.Response(200, json=answer)))
    said = await backend.generate(model, "hello", max_tokens=64)
    assert (said == "hi") == (status == "completed")
    row = row_of(name)
    assert (row["confirmed_requests"], row["unconfirmed_requests"]) == (1, 0), row
    assert (row["input_tokens"], row["cache_read_tokens"], row["output_tokens"]) == (900, 600, 40)
    await backend.aclose()


async def test_an_approved_video_question_is_counted_and_held_by_the_limit(video_rig, monkeypatch, tmp_path):
    from agents.core.llm import data_handling as dh
    from agents.core.llm import video_policy
    from tests.test_h513_data_handling import Audit, router

    rig, sent = video_rig, []
    settings_db.init_db(force=True)
    monkeypatch.setattr(dh, "_scope_key", lambda: b"synthetic-video-consent-key")
    for name, value in (("PROVIDER", "openai-compatible"), ("MODEL", "gpt-5-mini"),
                        ("BASE_URL", "https://model.example/v1"), ("ALLOW_REMOTE", "1")):
        monkeypatch.setenv(f"JARVIS_ROLE_VIDEO_{name}", value)
    target = video_policy.describe_video_data_target()
    dh.acknowledge(router(), target.provider, True, dh.role_target_scope(target), Audit(), target=dh.VIDEO_TARGET)
    rig.video.model_client_factory = lambda backend, **kw: llm_async_client(
        backend, transport=httpx.MockTransport(lambda request: sent.append(request) or _chat_answer()), **kw)

    async def ask():
        proposal = await rig.orch.tool_rpc.handle({"tool": "video_analyze", "args": {
            "video_url": str(rig.source), "question": "What happens?", "allow_remote": True}})
        assert proposal["reason"] == "approval_required", proposal
        await rig.worker.apply_decision(proposal["task_id"], "accept", decided_by="owner")
        await rig.worker.tick()
        return rig.queue.get(proposal["task_id"]).result

    assert (await ask())["status"] == "ok" and len(sent) == 1
    row = row_of("openai-compatible")
    assert (row["confirmed_requests"], row["input_tokens"], row["output_tokens"]) == (1, 1_000, 10)
    limit(0.000001)
    assert (await ask())["status"] != "ok" and len(sent) == 1


async def test_what_gemini_reads_into_its_cache_is_counted():
    settings_db.init_db(force=True)
    cache = ContextCache.__new__(ContextCache)
    cache._client = llm_async_client("gemini", transport=httpx.MockTransport(lambda request: httpx.Response(
        200, json={"name": "cachedContents/x", "usageMetadata": {"totalTokenCount": 40_000}})))
    from types import SimpleNamespace
    name = await cache._create(system_instruction="s", history=["h"], model=GEMINI, ttl_seconds=60,
                               lease=SimpleNamespace(api_key="synthetic"))
    from agents.core.llm.cost_estimator import price_row
    assert name and row_of("gemini")["cost_usd"] == pytest.approx(
        40_000 * price_row("gemini", GEMINI, 40_000)["input"] / 1e6, abs=1e-8)


# ── the provider's own bill ──────────────────────────────────────────────────────

class OpenRouter:
    """Charges its own price for every answer, and says at ``/key`` what it charged today."""

    def __init__(self):
        self.booked, self.others, self.status, self.cost = 0.0, 0.0, 200, 0.0123

    def __call__(self, request):
        if request.url.path.endswith("/key"):
            assert request.method == "GET" and request.headers["authorization"] == "Bearer synthetic"
            return httpx.Response(self.status, json={"data": {"usage": 99.0, "usage_daily": self.booked + self.others}})
        self.booked += self.cost
        return _chat_answer(cost=self.cost)


@pytest.fixture
def openrouter(hub, claude, monkeypatch):  # noqa: F811
    from agents.core.llm import egress

    provider = OpenRouter()
    make = egress.llm_async_client
    monkeypatch.setattr(egress, "llm_async_client", lambda name, **kw: make(
        name, **{**kw, "transport": httpx.MockTransport(provider)}))
    client = make("openrouter", base_url="https://openrouter.ai/api/v1", transport=httpx.MockTransport(provider))
    provider.backend = hub.orch.llm_router._compatible_backend = OpenRouterBackend("synthetic", client=client)
    return provider


async def test_the_days_total_is_what_openrouter_charged_and_the_check_says_so(hub, openrouter):
    for _ in range(2):
        await openrouter.backend.generate("vendor/unlisted-model", "hello")
    row = row_of("openrouter")
    # The model has no price here: the amount is OpenRouter's own.
    assert row["cost_usd"] == pytest.approx(0.0246) and (row["charged_requests"], row["unpriced_requests"]) == (2, 0)
    found = (await page(hub, "POST", CHECK)).json()
    assert (found["ok"], found["verdict"], found["difference_usd"]) == (True, "match", 0), found
    openrouter.others = 0.5
    found = (await page(hub, "POST", CHECK)).json()
    assert found["verdict"] == "provider_higher" and "$0.5000 less" in found["message"]
    openrouter.others = -0.0123
    assert (await page(hub, "POST", CHECK)).json()["verdict"] == "nerva_higher"
    openrouter.status = 401
    found = (await page(hub, "POST", CHECK)).json()
    assert (found["ok"], found["reason"]) == (False, "refused") and "401" in found["message"]


async def test_the_check_explains_a_difference_with_requests_that_were_not_confirmed(hub, openrouter):
    async def cut_off(request):
        openrouter.booked += 0.002
        raise httpx.ReadTimeout("gone", request=request)

    lost = llm_async_client("openrouter", base_url="https://openrouter.ai/api/v1", transport=httpx.MockTransport(cut_off))
    row = {"model": "openai/gpt-5-mini", "max_tokens": 4_000, "messages": []}

    async def lose():
        with pytest.raises(httpx.ReadTimeout):
            await lost.post("/chat/completions", json=row)

    await lose()
    found = (await page(hub, "POST", CHECK)).json()
    assert (found["verdict"], found["unconfirmed_requests"]) == ("within_unconfirmed", 1), found


async def test_the_terminal_shows_the_same_day_and_the_same_check(hub, openrouter):
    from tests.test_nerva_cli import _FakeHub, _run

    await openrouter.backend.generate("vendor/unlisted-model", "hello")
    earlier = f"{SPEND}?day=2030-01-01"
    answers = {f"GET {SPEND}": (await page(hub, "GET", SPEND)).json(),
               f"GET {earlier}": (await page(hub, "GET", earlier)).json(),
               f"POST {CHECK}": (await page(hub, "POST", CHECK)).json()}
    code, said, _, _ = _run(["usage", "--check"], _FakeHub(answers))
    assert code == 0 and "openrouter vendor/unlisted-model: $0.0123 (1 request, 1,000 tokens in, 10 out)" in said
    assert "cloud total: $0.0123" in said and "daily limit: none" in said and "they agree" in said
    openrouter.others = 1.0
    answers[f"POST {CHECK}"] = (await page(hub, "POST", CHECK)).json()
    code, said, _, _ = _run(["usage", "--check", "--json"], _FakeHub(answers))
    assert code == 1 and json.loads(said)["check"]["verdict"] == "provider_higher"
    code, said, _, _ = _run(["usage", "--day", "2030-01-01"], _FakeHub(answers))
    assert code == 0 and "nothing recorded" in said


async def test_the_check_is_the_owners_and_only_for_openrouter(hub, claude, monkeypatch):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app), base_url="http://testserver") as http:
        assert (await http.post(CHECK, headers={"X-Admin-Token": "guest-value"})).status_code in (401, 403)
    found = (await page(hub, "POST", CHECK)).json()
    assert (found["ok"], found["reason"]) == (False, "not_available")
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    assert (await page(hub, "POST", CHECK)).json()["reason"] == "strict_local"


# ── the day's page ───────────────────────────────────────────────────────────────

async def test_spending_from_before_the_requests_were_counted_is_neither_lost_nor_doubled(hub, claude):
    """The day of the update: the cost meter has a turn that has no request in the new file."""
    cost_tracker.record("steve", 1_000_000, 0, model=CLAUDE, route="claude", endpoint="anthropic")
    await hub.ask()
    shown = (await page(hub, "GET", SPEND)).json()
    assert shown["today_usd"] == pytest.approx(3.0 + claude.invoice(), abs=1e-5)
    limit(3.0)
    assert cloud_spend.blocked(hub.orch.llm_router) == cloud_ledger.REACHED


async def test_the_page_lists_the_requests_by_provider_and_model(hub, claude):
    await hub.ask()
    shown = (await page(hub, "GET", SPEND)).json()
    row, = shown["provider"]["rows"]
    assert (row["provider"], row["model"]) == ("anthropic", CLAUDE)
    same_as_the_provider(row, claude)
    assert json.dumps(shown).find("two plus two") == -1
    assert b"two plus two" not in cloud_ledger._path().read_bytes()
