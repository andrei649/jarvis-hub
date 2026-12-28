"""H419: the advisors and the writer of a committee answer share one budget of time, tokens and money,
and the reply says who advised, who wrote and what they used of it, also when it is opened again.

A real hub with loopback model servers behind the doors people use, and the tool loop with the hub's
own adapters over an in-memory transport. What a test says about a limit is what each server received.
"""
import asyncio
import contextlib
import io
import json

import httpx
import pytest

from agents.cli.nerva import Context
from agents.cli.nerva import main as nerva_main
from agents.core.llm import committee_budget, moa
from agents.core.llm.cost_estimator import price_row
from agents.core.llm.hybrid_router import HybridRouter
from tests.test_h076_runtime_control import SHARED, hub, on_the_hub, running  # noqa: F401
from tests.test_h364_message_model import DOORS, OWNER, door  # noqa: F401
from tests.test_h375_committee_in_chat import Model, conversation, council, prompt_of
from tests.test_h599_multi_model_answer import CLOUD, PricedCloud, receipt

TRIO = ("lm-studio:only-lm", "ollama:only-ollama", "gemini")
PUT = "/api/llm/moa/presets/"


def allowed(body):
    """The most a request let its model write, whatever the provider calls it."""
    return (body.get("max_tokens") or (body.get("options") or {}).get("num_predict")
            or (body.get("generationConfig") or {}).get("maxOutputTokens"))


# ── one budget, and who advised ──────────────────────────────────────────────


@on_the_hub
@DOORS
async def test_a_committee_turn_stays_in_one_budget_and_the_reply_keeps_who_advised(door, hub, path):  # noqa: F811
    cloud = await PricedCloud().attach(hub.orch)
    hub.set("llm", chat_cloud_models=True)
    body = {"proposers": [*TRIO, "ollama:absent"], "aggregator": f"lm-studio:{SHARED}", "min_quorum": 2, "timeout_s": 2,
            "max_seconds": 5, "max_output_tokens": 800, "max_cost_usd": 0.05}
    assert (await door.http.put(PUT + "trio", headers=OWNER, json=body)).status_code == 200
    session = await conversation(door, "one-budget")
    hub.ollama.free.clear()                                     # both models of this server are late
    hub.lm.script = ["2.1 million", "About 2.1 million."]
    started = asyncio.get_running_loop().time()
    said = await door.say(path, "/moa trio how many people live in Paris?", session)
    took = asyncio.get_running_loop().time() - started
    hub.ollama.free.set()
    assert said["reply"].startswith("About 2.1 million.") and took < 5
    advisor, writer = hub.lm.requests
    advisors = [advisor, *hub.ollama.requests, *cloud.wire]
    assert [allowed(row) for row in advisors] == [120, 120, 120, 120]       # 60% of 800, shared by four
    # The answers that came wrote 7 and 200; the late ones are counted at the most they could have written.
    assert allowed(writer) == 800 - 7 - 200 - 2 * 120
    text = receipt(said)
    for words in ("moa:trio: 2 of 4 advisors answered", "[M1] lm-studio:only-lm", "[M2] ollama:only-ollama: no answer within 2 s",
                  "[M3] gemini (gemini-2.5-flash)", f"written by lm-studio:{SHARED}", " s of 5 s",
                  "up to 454 of 800 output tokens", "of $0.05"):
        assert words in text, (words, text)
    # The receipt is saved with the reply: a page that opens the conversation later still has it.
    turns = (await door.http.get(f"/sessions/{session}/view", headers=OWNER)).json()["turns"]
    [kept] = [row for row in turns if row["role"] == "assistant" and row["content"].startswith("About")][-1]["reply_usage"]["committees"]
    assert kept.replace("\n", "; ") == text and "2.1 million" not in kept


@on_the_hub
async def test_a_budget_too_small_for_a_cloud_member_sends_it_nothing_and_says_the_amounts(door, hub):  # noqa: F811
    cloud = await PricedCloud().attach(hub.orch)
    hub.set("llm", chat_cloud_models=True)
    council("poor", proposers=TRIO[::2], min_quorum=1, max_cost_usd=0.001)
    session = await conversation(door, "poor")
    hub.lm.script = ["2.1 million", "About 2.1 million."]
    said = await door.say("/chat", "/moa poor how many?", session)
    text = receipt(said)
    assert said["reply"].startswith("About") and cloud.wire == []
    assert "[M2] gemini (gemini-2.5-flash): not asked: its request could cost up to $0.02" in text
    assert "is left of the $0.0006 that the advisors may use of the preset's $0.001" in text and "$0 of $0.001" in text
    # The same amount is no obstacle to the next message: nothing of it was kept.
    assert "answer from" in (await door.say("/chat", "and without it?", session))["reply"]


@on_the_hub
async def test_a_cloud_model_is_let_write_no_more_than_the_money_for_it_buys(door, hub):  # noqa: F811
    cloud = await PricedCloud("from the cloud").attach(hub.orch)
    hub.set("llm", chat_cloud_models=True)
    council("careful", proposers=TRIO[::2], aggregator="gemini", max_cost_usd=0.02)
    session = await conversation(door, "careful")
    hub.lm.script = ["2.1 million"]
    assert "from the cloud" in (await door.say("/chat", "/moa careful how many?", session))["reply"]
    price, spent = price_row("gemini", CLOUD), 0.0
    advisor, writer = cloud.wire
    for body, room in ((advisor, 0.012), (writer, 0.02)):
        most = (len(json.dumps(body, ensure_ascii=False).encode()) / 2 * price["input"] + allowed(body) * price["output"]) / 1_000_000
        assert 32 <= allowed(body) < 8192 and spent + most <= room        # 8192: what it is let write without a budget
        spent += (1000 * price["input"] + 200 * price["output"]) / 1_000_000
    assert allowed(writer) > allowed(advisor)                             # what the advisor left is the writer's
    assert moa.recent_runs()[0]["budget"]["cost_usd"] == pytest.approx(spent)


@on_the_hub
@DOORS
async def test_a_writer_that_no_longer_fits_is_not_asked_and_the_turn_says_so(door, hub, path):  # noqa: F811
    cloud = await PricedCloud("written in the cloud").attach(hub.orch)
    hub.set("llm", chat_cloud_models=True)
    session = await conversation(door, "no-room")
    council("away", aggregator="gemini", max_cost_usd=0.0005)
    refused = (await door.say(path, "/moa away how many?", session))["reply"]
    assert refused.startswith("⚠️") and "gemini (gemini-2.5-flash) was not asked: its request could cost up to" in refused
    assert "of the $0.0005 that the preset has for one answer" in refused and "Raise the preset's budget" in refused
    assert cloud.wire == [] and len(hub.lm.requests) == 1
    # Without a price nobody can say that it fits, and then the advisors are not paid either.
    hub.orch.llm_router._gemini_model = "gemini-nobody-priced"
    for server in (hub.lm, hub.ollama):
        server.requests.clear()
    refused = (await door.say(path, "/moa away how many?", session))["reply"]
    assert "gemini-nobody-priced" in refused and "no known price" in refused and "Nothing was sent" in refused
    assert cloud.wire == [] == hub.lm.requests == hub.ollama.requests


@on_the_hub
async def test_a_reply_that_the_budget_cut_says_which_limit_to_raise(door, hub):  # noqa: F811
    council("brief", max_output_tokens=108)          # 32 for each advisor; 14 are used, and the writer reports 94
    session = await conversation(door, "cut")
    real = hub.lm.handler.do_POST

    def cut(handler):
        json_of, handler._json = handler._json, lambda body, status=200: json_of(shortened(body), status)
        real(handler)

    def shortened(body):
        if any("Paris has" in str(row.get("message")) for row in body.get("choices") or []):
            body["choices"][0]["finish_reason"], body["usage"]["completion_tokens"] = "length", 94
        return body

    hub.lm.handler.do_POST = cut
    try:
        hub.lm.script = ["advice", "Paris has about"]
        said = await door.say("/chat", "/moa brief how many?", session)
    finally:
        hub.lm.handler.do_POST = real
    assert allowed(hub.lm.requests[-1]) == 94
    notes = {note["code"]: note["text"] for note in said["notices"]}
    assert "budget of moa:brief" in notes["committee_cut_off"] and "reply_cut_off" not in notes


@on_the_hub
async def test_a_model_without_a_known_price_counts_with_the_tokens_it_reported(door, hub):  # noqa: F811
    await PricedCloud("from the cloud").attach(hub.orch)
    hub.set("llm", chat_cloud_models=True)
    hub.orch.llm_router._gemini_model = "gemini-nobody-priced"
    council("unpriced", proposers=TRIO[::2], aggregator="gemini", max_output_tokens=2000)
    session = await conversation(door, "unpriced")
    hub.lm.script = ["2.1 million"]
    text = receipt(await door.say("/chat", "/moa unpriced how many?", session))
    assert " 407 of 2,000 output tokens" in text and "up to" not in text      # 7, and 200 for each cloud request


# ── over every round of the writer, and for each answer alone ────────────────


class Rounds:
    """A writer that asks for a tool until it is stopped, over the hub's own LM Studio adapter."""

    def __init__(self, tokens, *, hang_at=0, unloaded_at=0):
        self.tokens, self.hang_at, self.unloaded_at, self.wire = tokens, hang_at, unloaded_at, []

    async def __call__(self, request):
        self.wire.append(json.loads(request.content))
        if len(self.wire) == self.hang_at:
            await asyncio.sleep(5)
        if len(self.wire) == self.unloaded_at:
            return httpx.Response(400, json={"error": "Model unloaded."})
        called = {"id": f"c{len(self.wire)}", "type": "function",
                  "function": {"name": "lookup", "arguments": json.dumps({"q": str(len(self.wire))})}}
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [called]}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": self.tokens}})


@contextlib.asynccontextmanager
async def tool_loop(monkeypatch, tmp_path, rounds, **preset):
    from agents.core.agent_runtime import AgentToolRuntime
    from agents.core.llm.base import LMStudioBackend
    from agents.core.llm.egress import llm_async_client
    from agents.core.tool_rpc import ToolRPCServer

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "")
    server = ToolRPCServer()
    server.register_tool("lookup", lambda args: {"found": args["q"]}, description="look something up",
                         input_schema={"type": "object", "properties": {"q": {"type": "string"}}})
    writer, advisor = LMStudioBackend("http://127.0.0.1:1234"), Model("look it up")
    await writer.client.aclose()
    writer.client = llm_async_client("lm-studio", base_url="http://127.0.0.1:1234", transport=httpx.MockTransport(rounds))
    router = HybridRouter()
    router._backend, router._backend_name, router._local_available, router._local_model = writer, "lm-studio", True, "writer"
    router._ollama_backend, router._ollama_available = advisor, True
    council("acting", proposers=("ollama:a", "ollama:b"), aggregator="local", **preset)
    moa.clear_recent_runs()
    backend, model, _route = router.resolve_moa_preset("jarvis", "acting")
    try:
        yield lambda: AgentToolRuntime(server, enabled=lambda: True).run_result(
            agent_id="jarvis", backend=backend, model=model, prompt="what is it?", system="be brief", max_tokens=300)
    finally:
        await writer.client.aclose()


@pytest.mark.asyncio
async def test_every_round_of_the_writer_spends_the_same_tokens_until_none_are_left(monkeypatch, tmp_path):
    rounds = Rounds(250)
    async with tool_loop(monkeypatch, tmp_path, rounds, max_output_tokens=1000) as run:
        with pytest.raises(moa.CommitteeUnanswered, match="the 1,000 output tokens that the preset has for one answer are used up"):
            await run()
    # 300 for each advisor, which nobody counted; then what is left, round by round.
    assert [body["max_tokens"] for body in rounds.wire] == [300, 150]
    [entry] = moa.recent_runs()
    assert entry["budget"]["max_output_tokens"] == 1000 and entry["ok"] is False
    assert entry["aggregator"]["output_tokens"] == 500 and entry["budget"]["output_tokens"] == 1100


@pytest.mark.asyncio
async def test_a_request_that_was_refused_and_sent_again_counts_once(monkeypatch, tmp_path):
    rounds = Rounds(250, unloaded_at=1)
    async with tool_loop(monkeypatch, tmp_path, rounds, max_output_tokens=1000) as run:
        with pytest.raises(moa.CommitteeUnanswered, match="output tokens that the preset has for one answer are used up"):
            await run()
    # Both advisors, nobody counted them: 600. The first round at its most: 300. So 100 are left for the second.
    assert [body["max_tokens"] for body in rounds.wire] == [300, 300, 100]


@pytest.mark.asyncio
async def test_a_writer_is_stopped_when_the_time_of_the_whole_answer_is_over(monkeypatch, tmp_path):
    monkeypatch.setattr(committee_budget, "MIN_SECONDS", 0.1)
    rounds = Rounds(1, hang_at=3)
    async with tool_loop(monkeypatch, tmp_path, rounds, max_seconds=0.5) as run:
        started = asyncio.get_running_loop().time()
        with pytest.raises(moa.CommitteeUnanswered, match="all that the preset's budget had left"):
            await run()
    assert asyncio.get_running_loop().time() - started < 3 and len(rounds.wire) == 3
    assert moa.recent_runs()[0]["budget"]["seconds"] == pytest.approx(0.5, abs=0.3)


@pytest.mark.asyncio
async def test_two_answers_at_once_do_not_spend_each_others_budget(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "")
    asked = []

    class Counting(Model):
        async def generate(self, model, prompt, system="", max_tokens=1024, temperature=0.7):
            asked.append(max_tokens)
            await asyncio.sleep(0.01)
            return await super().generate(model, prompt, system, max_tokens, temperature)

    router = HybridRouter()
    router._backend, router._backend_name, router._local_available, router._local_model = Counting("yes"), "lm-studio", True, "m"
    council("twins", proposers=("local", "local-deep"), aggregator="local", max_output_tokens=1000)
    backend = router.resolve_moa_preset("jarvis", "twins")[0]
    runs = await asyncio.gather(*(backend.convene("q", max_tokens=0) for _ in range(3)))
    assert sorted(asked) == [300] * 6 + [400] * 3
    assert [run.entry["budget"]["output_tokens"] for _answer, run in runs] == [1000] * 3


# ── the presets people keep ──────────────────────────────────────────────────


def nerva(*words):
    out, err = io.StringIO(), io.StringIO()
    return nerva_main(["moa", *words], context=Context(environ={}, out=out, err=err)), out.getvalue(), err.getvalue()


@pytest.mark.parametrize(("option", "says"), [
    (("--max-seconds", "2"), "max_seconds must be 0 (no limit) or between 5 and 3600"),
    (("--max-seconds", "nan"), "max_seconds must be"),
    (("--max-output-tokens", "106"), "max_output_tokens must be 0 (no limit) or between 107 and 1000000 with 2 proposers"),
    (("--max-cost", "-1"), "max_cost_usd must be"),
    (("--max-cost", "inf"), "max_cost_usd must be"),
])
def test_a_budget_that_cannot_be_kept_is_not_saved(monkeypatch, tmp_path, option, says):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    code, _out, err = nerva("set", "c", "--proposers", "local,local-deep", "--aggregator", "local", "--offline", *option)
    assert code != 0 and says in err and moa.list_presets() == []


def test_a_new_preset_has_a_budget_an_older_one_keeps_none_and_a_copy_keeps_its_own(monkeypatch, tmp_path):
    from agents.core.profile_bundle_files import _committee, _committee_row

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    members = ("--proposers", "local,local-deep", "--aggregator", "local", "--offline")
    assert nerva("set", "plain", *members)[0] == 0
    assert nerva("set", "own", *members, "--max-seconds", "90", "--max-output-tokens", "4000", "--max-cost", "0.05")[0] == 0
    path = moa._store_path()
    held = json.loads(path.read_text(encoding="utf-8"))
    held["presets"]["older"] = {key: value for key, value in held["presets"]["plain"].items() if not key.startswith("max_")}
    path.write_text(json.dumps(held), encoding="utf-8")
    code, listed, _err = nerva("list", "--offline")
    assert code == 0
    lines = {line.split(" ")[2]: line for line in listed.splitlines()}
    assert "one answer has 600 s, 65,536 output tokens" in lines["moa:plain"]
    assert "one answer has 90 s, 4,000 output tokens, $0.05" in lines["moa:own"]
    assert "one answer has no budget of its own" in lines["moa:older"]
    for name in ("plain", "own", "older"):                      # through an exported profile and back
        preset = moa.get_preset(name)
        assert _committee(name, json.loads(json.dumps(_committee_row(preset)))) == (preset, "")


@on_the_hub
async def test_moa_lists_the_budget_and_a_run_from_the_terminal_shows_what_was_used(door, hub):  # noqa: F811
    council(max_output_tokens=2000, max_cost_usd=0.05)
    session = await conversation(door, "listed")
    assert "one answer has 600 s, 2,000 output tokens, $0.05" in (await door.say("/chat", "/moa", session))["reply"]
    answer = await door.http.post("/api/llm/moa/run", headers=OWNER, json={"preset": "council", "prompt": "tea or coffee?"})
    ctx = Context(environ={}, out=io.StringIO(), err=io.StringIO())
    ctx.client = lambda *a, **k: type("Client", (), {"request": lambda self, *a, **k: answer.json()})()
    assert nerva_main(["moa", "run", "council", "tea or coffee?"], context=ctx) == 0
    assert "s of 600 s, 21 of 2,000 output tokens, $0 of $0.05" in ctx.out.getvalue()
    assert (await door.http.put(PUT + "bad", headers=OWNER, json={
        "proposers": ["local", "local-deep"], "aggregator": "local", "max_output_tokens": 50})).status_code == 422
