"""H375: a named preset of advisor models and one writer answers a turn, in chat and in the API.

The doors people use (``/moa``, ``/model``, the composer's model for one message, ``/v1``, ``nerva``)
in front of a real hub with two loopback model servers. What a test says about a model is what
each server received.
"""
import asyncio
import io
import json

import httpx
import pytest

from agents.cli.nerva import Context
from agents.cli.nerva import main as nerva_main
from agents.core.llm import moa
from agents.core.llm.base import LLMBackend
from agents.core.llm.hybrid_router import HybridRouter
from tests.h058_access_fixture import allow_user_tier
from tests.test_h076_runtime_control import (  # noqa: F401
    GUEST,
    SHARED,
    hub,
    on_the_hub,
    running,
)
from tests.test_h364_message_model import DOORS, OWNER, door  # noqa: F401

ADVICE_LM, ADVICE_OLLAMA = "the lm advisor says tea", "the ollama advisor says coffee"
WRITTEN = "Tea it is."


def council(name="council", *, proposers=("lm-studio:only-lm", "ollama:only-ollama"), aggregator=f"lm-studio:{SHARED}", **more):
    return moa.save_preset(moa.validate_preset(name, proposers=list(proposers), aggregator=aggregator, **more))


async def settled(turn):
    """*turn*, and then what it left running: a title's request would take an answer meant for the committee."""
    before = asyncio.all_tasks()
    result = await turn
    if left := asyncio.all_tasks() - before:
        await asyncio.wait(left, timeout=20)          # on a busy machine the title is asked for seconds later
    return result


async def conversation(door, name):  # noqa: F811
    return await settled(door.conversation(name))


def answers(hub, *written):  # noqa: F811
    """One committee round: each advisor's answer, then what the writer says."""
    hub.lm.script = [ADVICE_LM, *(written or (WRITTEN,))]
    hub.ollama.script = [ADVICE_OLLAMA]


def prompt_of(body):
    return json.dumps(body, ensure_ascii=False)


def assert_the_committee_answered(hub, question):  # noqa: F811
    assert hub.lm.models_asked == ["only-lm", SHARED] and hub.ollama.models_asked == ["only-ollama"]
    advisor, writer = hub.lm.requests
    assert question in prompt_of(advisor) and question in prompt_of(hub.ollama.requests[0])
    assert ADVICE_LM not in prompt_of(advisor) and ADVICE_LM not in prompt_of(hub.ollama.requests[0])
    assert all(part in prompt_of(writer) for part in (question, ADVICE_LM, ADVICE_OLLAMA))


# ── the doors ────────────────────────────────────────────────────────────────


@on_the_hub
@DOORS
async def test_moa_asks_one_question_of_the_named_preset_and_the_next_message_is_as_before(door, hub, path):  # noqa: F811
    council()
    session = await conversation(door, "one-shot")
    answers(hub)
    said = await door.say(path, "/moa council tea or coffee?", session)
    assert WRITTEN in said["reply"]
    assert_the_committee_answered(hub, "tea or coffee?")
    assert {row["model"] for row in said["model_calls"]} == {"only-lm", "only-ollama", SHARED}
    hub.lm.requests.clear()
    await door.say(path, "and now?", session)
    assert hub.lm.models_asked == [SHARED] and len(hub.ollama.requests) == 1
    # The question was a message of this conversation, and so was its answer.
    assert WRITTEN in prompt_of(hub.lm.requests[0])


@on_the_hub
@DOORS
async def test_a_preset_is_chosen_like_any_model_for_a_conversation_and_for_one_message(door, hub, path):  # noqa: F811
    council()
    session = await conversation(door, "chosen")
    said = (await door.say("/chat", "/model moa:council", session))["reply"]
    assert "moa:council now answers this conversation" in said and "only-lm" in said and "3 models" in said
    answers(hub)
    assert WRITTEN in (await door.say(path, "tea or coffee?", session))["reply"]
    assert_the_committee_answered(hub, "tea or coffee?")
    assert "moa:council" in (await door.say("/chat", "/model", session))["reply"]
    await door.say("/chat", "/model default", session)

    for body in ({"model": "moa:council"}, {"provider": "moa", "model": "council"}):
        hub.lm.requests.clear()
        hub.ollama.requests.clear()
        answers(hub)
        assert WRITTEN in (await door.say(path, "tea or coffee?", session, **body))["reply"]
        assert_the_committee_answered(hub, "tea or coffee?")
    offered = (await door.http.get("/api/chat/models", headers=OWNER)).json()["committees"]
    assert [(row["provider"], row["model"], row["local"], row["problem"]) for row in offered] == [("moa", "council", True, "")]
    assert offered[0]["members"] == ["lm-studio:only-lm", "ollama:only-ollama", f"lm-studio:{SHARED}"]


@on_the_hub
async def test_two_presets_differ_in_who_advises_and_who_writes(door, hub):  # noqa: F811
    council()
    council("other", proposers=("ollama:only-ollama", f"ollama:{SHARED}"), aggregator="lm-studio:only-lm")
    session = await conversation(door, "two-presets")
    hub.lm.script = ["written by the other one"]
    assert "written by the other one" in (await door.say("/chat", "/moa other a question", session))["reply"]
    assert sorted(hub.ollama.models_asked) == ["only-ollama", SHARED] and hub.lm.models_asked == ["only-lm"]


@on_the_hub
async def test_moa_without_a_question_lists_the_presets_and_a_wrong_name_asks_nobody(door, hub):  # noqa: F811
    session = await conversation(door, "listing")
    assert "no presets" in (await door.say("/chat", "/moa", session))["reply"].lower()
    council(description="two on this machine")
    listed = (await door.say("/chat", "/moa", session))["reply"]
    assert "council" in listed and "only-lm" in listed and "two on this machine" in listed and "/moa council" in listed
    # howard, who takes questions of this kind, works with his own model: he does not answer for the preset.
    answers(hub)
    assert WRITTEN in (await door.say("/chat", "/moa council who is right?", session))["reply"]
    # One preset: a question alone goes to it. Two, and none is active: say which.
    answers(hub)
    assert WRITTEN in (await door.say("/chat", "/moa tea or coffee?", session))["reply"]
    council("second")
    hub.lm.requests.clear()
    assert "Which preset" in (await door.say("/chat", "/moa tea or coffee?", session))["reply"]
    for name in ("moa:gone", "moa:Not A Name", "moa:"):
        said = (await door.say("/chat", f"/model {name}", session))["reply"]
        assert "now answers" not in said
    answer = await door.post("/chat", "hello", session, model="moa:gone")
    assert answer.status_code == 409 and "gone" in answer.json()["detail"] and "council, second" in answer.json()["detail"]
    assert hub.lm.requests == []


@on_the_hub
@DOORS
@pytest.mark.parametrize("question", ["what did I write about docker security?", "is the server backup fine?",
                                      "who is Ada Lovelace?"])
async def test_a_question_several_agents_could_take_is_asked_once_and_its_marks_reach_the_reader(  # noqa: F811
        door, hub, path, question):  # noqa: F811
    council()
    session = await conversation(door, "routed")
    split = "- Date: [M1] says May, [M2] says June; this follows [M1]."
    for pinned in (False, True):
        if pinned:
            await door.say("/chat", "/model moa:council", session)
        for server in (hub.lm, hub.ollama):
            server.requests.clear()
        answers(hub, split)
        said = await door.say(path, question, session, **({} if pinned else {"model": "moa:council"}))
        assert_the_committee_answered(hub, question)
        assert said["reply"].startswith(split) and "[M2] ollama:only-ollama" in said["reply"]


@on_the_hub
async def test_a_question_for_howard_is_answered_by_the_preset_named_for_that_message_alone(door, hub):  # noqa: F811
    council()
    session = await conversation(door, "howard")
    question = "what did I do on monday?"
    answers(hub)
    assert WRITTEN in (await door.say("/chat", question, session, model="moa:council"))["reply"]
    assert_the_committee_answered(hub, question)
    # For a whole conversation, and when he is called by name, he works with his own model and says so.
    await door.say("/chat", "/model moa:council", session)
    said = await door.say("/chat", question, session)
    assert "own_model_howard" in {note["code"] for note in said["notices"]}
    said = await door.say("/chat", "howard, what did I do on monday?", session, model="moa:council")
    assert "own_model_howard" in {note["code"] for note in said["notices"]}


@on_the_hub
async def test_a_question_for_the_agent_that_works_only_in_the_cloud_is_answered_by_the_preset(door, hub):  # noqa: F811
    council()
    session = await conversation(door, "athena")
    question = "which brand strategy is better?"
    assert (await hub.orch.router.classify(question, hub.orch.agents)).target_agents == ["athena"]
    for text, body in ((f"/moa council {question}", {}), (question, {"model": "moa:council"})):
        for server in (hub.lm, hub.ollama):
            server.requests.clear()
        answers(hub)
        assert WRITTEN in (await door.say("/chat", text, session, **body))["reply"]
        assert_the_committee_answered(hub, question)


@on_the_hub
async def test_a_guest_neither_asks_a_preset_nor_sees_one(door, hub, monkeypatch, tmp_path):  # noqa: F811
    council()
    allow_user_tier(monkeypatch, tmp_path)                    # every command a guest can be allowed
    said = await hub.say("/moa council what is in the mail?", who=GUEST)
    assert "council" not in said.replace("/moa council", "") and hub.lm.requests == [] == hub.ollama.requests
    answers(hub)
    assert WRITTEN in await settled(hub.say("/moa council what is in the mail?"))      # the owner's does


@on_the_hub
async def test_a_preset_deleted_after_it_was_chosen_refuses_and_nobody_answers_in_its_place(door, hub):  # noqa: F811
    council()
    session = await conversation(door, "deleted")
    await door.say("/chat", "/model moa:council", session)
    moa.delete_preset("council")
    reply = (await door.say("/chat", "hello", session))["reply"]
    assert "Nothing was sent" in reply and "council" in reply and "/model default" in reply
    assert hub.lm.requests == [] == hub.ollama.requests


@on_the_hub
async def test_joining_the_answers_of_several_agents_asks_the_writer_alone(door, hub):  # noqa: F811
    council()
    moa.set_active_preset("council")
    hub.lm.requests.clear()
    assert await hub.orch._synthesize({"athena": "one part", "stark": "the other"}, None)
    assert hub.lm.models_asked == [SHARED] and hub.ollama.requests == []


@on_the_hub
async def test_the_openai_api_offers_the_owners_presets_as_models_and_answers_with_one(  # noqa: F811
        door, hub, tmp_path):  # noqa: F811
    from agents.core.openai_api import policy
    from agents.core.openai_api.store import OpenAIApiStore, set_store

    council()
    store = OpenAIApiStore(tmp_path / "openai_api.db")
    set_store(store)
    policy.GATE.reset()
    hub.set("openai_api", enabled=True)
    try:
        owner, guest = ({"Authorization": f"Bearer {store.issue(name, owner=name == 'mine')[0]}"}
                        for name in ("mine", "theirs"))

        async def ids(headers):
            return [m["id"] for m in (await door.http.get("/v1/models", headers=headers)).json()["data"]]

        assert "moa:council" in await ids(owner) and not [one for one in await ids(guest) if "moa" in one]
        ask = {"model": "moa:council", "messages": [{"role": "user", "content": "tea or coffee?"}]}
        answers(hub)
        answer = await settled(door.http.post("/v1/chat/completions", headers=owner, json=ask))
        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert body["model"] == "moa:council" and body["choices"][0]["message"]["content"] == WRITTEN
        assert_the_committee_answered(hub, "tea or coffee?")
        assert body["usage"]["total_tokens"] == 3 * 18                       # every model's tokens

        for question in ("what did I do on monday?", "explain this firewall threat"):   # howard's, ultron's
            for server in (hub.lm, hub.ollama):
                server.requests.clear()
            answers(hub)
            answer = await settled(door.http.post("/v1/chat/completions", headers=owner, json={
                "model": "moa:council", "messages": [{"role": "user", "content": question}]}))
            assert answer.json()["choices"][0]["message"]["content"] == WRITTEN
            assert_the_committee_answered(hub, question)

        for server in (hub.lm, hub.ollama):
            server.requests.clear()
        answers(hub)
        streamed = await settled(door.http.post("/v1/chat/completions", headers=owner, json={**ask, "stream": True}))
        assert WRITTEN in streamed.text and "[DONE]" in streamed.text
        answers(hub)
        whole = await door.http.post("/v1/responses", headers=owner, json={"model": "moa:council", "input": "tea?"})
        assert whole.json()["output_text"] == WRITTEN
        hub.lm.requests.clear()
        assert (await door.http.post("/v1/chat/completions", headers=guest, json=ask)).status_code == 404
        gone = await door.http.post("/v1/chat/completions", headers=owner, json={**ask, "model": "moa:gone"})
        assert gone.status_code == 404 and hub.lm.requests == []
    finally:
        set_store(None)
        policy.GATE.reset()


@on_the_hub
async def test_the_run_route_and_the_terminal_ask_a_preset_and_show_each_model(door, hub):  # noqa: F811
    council()
    answers(hub)
    answer = await door.http.post("/api/llm/moa/run", headers=OWNER, json={"preset": "council", "prompt": "tea or coffee?"})
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["answer"] == WRITTEN
    assert_the_committee_answered(hub, "tea or coffee?")
    rows = [*body["telemetry"]["proposers"], body["telemetry"]["aggregator"]]
    assert [(row["model"], row["input_tokens"], row["output_tokens"], row["cost_usd"]) for row in rows] == [
        ("only-lm", 11, 7, 0.0), ("only-ollama", 11, 7, 0.0), (SHARED, 11, 7, 0.0)]

    out = io.StringIO()
    seen = []

    class Client:
        def request(self, method, path, body=None):
            seen.append((method, path))
            return answer.json()

    ctx = Context(environ={}, out=out, err=io.StringIO())
    ctx.client = lambda *a, **k: Client()
    assert nerva_main(["moa", "run", "council", "tea or coffee?"], context=ctx) == 0
    assert WRITTEN in out.getvalue() and seen == [("POST", "/api/llm/moa/run")]
    for name in ("only-lm", "only-ollama", SHARED):
        assert name in out.getvalue()


# ── advisors advise, the writer acts ─────────────────────────────────────────


class Model(LLMBackend):
    """A model behind the router that writes the same text each time."""

    supports_tools = True

    def __init__(self, text):
        self.text, self.prompts, self.rounds = text, [], 0

    async def is_available(self):
        return True

    async def list_models(self):
        return []

    async def generate(self, model, prompt, system="", max_tokens=1024, temperature=0.7):
        self.prompts.append((prompt, system))
        return self.text

    async def generate_tool_turn(self, model, messages, tools, max_tokens=1024, temperature=0.7):
        self.rounds += 1
        return await super().generate_tool_turn(model, messages, tools, max_tokens, temperature)


@pytest.mark.asyncio
async def test_the_writer_calls_the_tools_and_the_advisors_are_asked_once_and_offered_none(monkeypatch, tmp_path):
    from agents.core.agent_runtime import AgentToolRuntime
    from agents.core.llm.base import LMStudioBackend
    from agents.core.llm.egress import llm_async_client
    from agents.core.tool_rpc import ToolRPCServer

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "")
    ran, wire = [], []
    server = ToolRPCServer()
    server.register_tool("lookup", lambda args: ran.append(args["q"]) or {"found": "42"}, description="look something up",
                         input_schema={"type": "object", "properties": {"q": {"type": "string"}}})

    async def lm_studio(request):
        wire.append(json.loads(request.content))
        called = {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": '{"q": "answer"}'}}
        message = ({"role": "assistant", "content": "", "tool_calls": [called]} if len(wire) == 1 else
                   {"role": "assistant", "content": "It is 42."})
        return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 100, "completion_tokens": 10}})

    writer, advisor = LMStudioBackend("http://127.0.0.1:1234"), Model("ask the register first")
    await writer.client.aclose()
    writer.client = llm_async_client("lm-studio", base_url="http://127.0.0.1:1234", transport=httpx.MockTransport(lm_studio))
    router = HybridRouter()
    router._backend, router._backend_name, router._local_available, router._local_model = writer, "lm-studio", True, "writer"
    router._ollama_backend, router._ollama_available = advisor, True
    council("acting", proposers=("ollama:a", "ollama:b"), aggregator="local", min_quorum=2)
    moa.clear_recent_runs()
    backend, model, _route = router.resolve_moa_preset("jarvis", "acting")
    result = await AgentToolRuntime(server, enabled=lambda: True).run_result(
        agent_id="jarvis", backend=backend, model=model, prompt="what is it?", system="be brief")
    await writer.client.aclose()
    assert result.reply == "It is 42." and ran == ["answer"]
    assert len(advisor.prompts) == 2 and advisor.rounds == 0              # each advisor once, never with a tool
    assert all("cannot act" in system for _prompt, system in advisor.prompts)
    assert [[tool["function"]["name"] for tool in body["tools"]] for body in wire] == [["lookup"], ["lookup"]]
    for body in wire:                                                     # the advice stays in front of the writer
        assert prompt_of(body).count("ask the register first") == 2
    assert "42" in prompt_of(wire[1]["messages"][-1])
    [run] = moa.recent_runs()                                             # two rounds, one answer
    assert (run["aggregator"]["input_tokens"], run["aggregator"]["output_tokens"]) == (200, 20)


@pytest.mark.asyncio
async def test_a_preset_follows_the_hubs_servers_and_never_a_backend_it_was_built_with_before(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_STRICT_LOCAL", "")
    router = HybridRouter()
    old, new = Model("old"), Model("new")
    router._backend, router._backend_name, router._local_available, router._local_model = old, "lm-studio", True, "m"
    council("moving", proposers=("local", "local-deep"), aggregator="local")
    await router.resolve_moa_preset("jarvis", "moving")[0].generate("moa:moving", "q")
    router._backend = new
    asked = len(old.prompts)
    assert await router.resolve_moa_preset("jarvis", "moving")[0].generate("moa:moving", "q") == "new"
    assert len(old.prompts) == asked
