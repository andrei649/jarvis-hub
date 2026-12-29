"""H669: ``/btw`` is asked after the very bytes the model read for the last message, where that is
possible; how much the two requests share is compared with the other way of asking and shown; and
whatever the model answers, nothing happens.

Real chat routes over a real orchestrator (the rig of ``test_h374_provider_chain``); LM Studio is an
in-process transport under the real adapter that keeps what it was sent.
"""
import asyncio
import gc
import json

import httpx
import pytest

from agents.core import context_quality, prompt_prefix, settings_db, side_fork, slash_access
from agents.core.commands import Principal
from agents.core.orchestrator import _active_session
from tests import test_h374_provider_chain as chain

hub, booted = chain.hub, chain.booted

SECRET = "sk-" + "A1b2C3d4" * 6
LONG = "The old map of the harbour shows a pier that was never built. " * 6


@pytest.fixture
async def talk(hub, monkeypatch):  # noqa: F811
    prompt_prefix.forget()
    side_fork.forget()
    hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False
    hub.orch.llm_router.set_active_model("first")
    monkeypatch.setenv("JARVIS_AUX_ONESHOT_MODEL", "")

    def use(**settings):
        settings_db.put_category("memory", {"session_titles": False, "recall_enabled": False, **settings})
        hub.orch.load_runtime_settings()

    def answer(row):
        return chain.local_reply("On the beside." if _is_side(row) else "Noted.", stream=row.stream)

    async def say(message, path="/chat", **extra):
        hub.sent.clear()
        return (await hub.ask(path=path, message=message, **extra))["said"]

    async def report():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app),
                                     base_url="http://testserver") as http:
            got = await http.get(f"/sessions/{hub.sid}/context", headers={"X-Admin-Token": "owner-value"})
        return got.json()["quality"]["side_question"]

    use()
    hub.answers = {"lm-studio": answer}
    hub.use, hub.say, hub.report = use, say, report
    yield hub
    prompt_prefix.forget()
    side_fork.forget()


def _text(row):
    return row.body["messages"][-1]["content"]


def _is_side(row):
    return "Side question:" in _text(row) or "Question about this conversation:" in _text(row)


def _system(row):
    return next((message["content"] for message in row.body["messages"] if message["role"] == "system"), "")


async def _state(hub):  # noqa: F811
    """Everything a side question could have changed."""
    queue = getattr(hub.orch, "autonomy_queue", None)
    return {"turns": await hub.orch.memory.get_history(hub.sid),
            "clock": hub.orch.checkpoints.clock_snapshot(hub.sid),
            "queue": queue.stats() if queue is not None else None,
            "core": hub.orch._living_core_memory_block(freeze=False),
            "vectors": hub.orch.memory._vector_count(),
            "review": hub.orch.conversation_clean(hub.sid)}


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_btw_goes_after_the_bytes_of_the_last_request_and_leaves_no_trace(talk, path):
    await talk.say(f"The boat is called Marea Neagra. {LONG}", path=path)
    [parent] = list(talk.sent)
    before = await _state(talk)
    assert await talk.say("/btw what is the boat called?", path=path) == "On the beside."
    [side] = talk.sent
    assert _system(side) == _system(parent) and _system(parent)
    assert _text(side).startswith(_text(parent))
    rest = _text(side)[len(_text(parent)):]
    assert rest.rstrip().endswith("Side question: what is the boat called?")
    assert "assistant: Noted." in rest, "the reply the request could not hold"
    assert "tools" not in side.body, "no tool is offered"
    assert await _state(talk) == before

    # The reuse, beside what a transcript of the same conversation would have shared.
    said = await talk.report()
    assert said["mode"] == "continued"
    assert said["same_tokens"] > 0.6 * said["prompt_tokens"]
    assert said["same_tokens"] > said["as_transcript"]["same_tokens"] == 0
    assert "Last side question: asked as a continuation" in await talk.say("/context")

    # The next message is what it would have been without the question.
    await talk.say("And its colour?", path=path)
    assert "beside" not in json.dumps(talk.sent[-1].body) and "Side question" not in json.dumps(talk.sent[-1].body)


async def test_the_earlier_messages_a_request_left_out_are_added_so_the_whole_conversation_is_read(talk):
    talk.use(context_window=4)
    await talk.say("The first thing I say is about the lighthouse.")
    for n in range(4):
        await talk.say(f"Then number {n}.")
    parent = talk.sent[-1]
    assert "lighthouse" not in _text(parent)
    await talk.say("/btw what did I say first?")
    [side] = talk.sent
    assert _text(side).startswith(_text(parent))
    assert "user: The first thing I say is about the lighthouse." in _text(side)[len(_text(parent)):]
    assert (await talk.report())["mode"] == "continued"


async def test_a_second_side_question_and_a_command_in_between_still_continue(talk):
    await talk.say(LONG)
    parent = talk.sent[-1]
    for question in ("/btw one?", "/btw two?"):
        await talk.say(question)
        assert _text(talk.sent[-1]).startswith(_text(parent))
    await talk.say("/context")
    await talk.say("/btw three?")
    assert _text(talk.sent[-1]).startswith(_text(parent)) and "/context" not in _text(talk.sent[-1])


@pytest.mark.parametrize("case", ["credential", "edited", "other model", "guest", "restart", "compacted", "memory",
                                  "mail address", "tools", "recalled", "cloud", "imported", "unanswered"])
async def test_what_may_not_be_sent_again_is_asked_as_a_redacted_transcript(talk, monkeypatch, case):
    reasons = {"credential": "masked", "mail address": "masked", "edited": "changed", "other model": "other_model",
               "guest": "not_owner", "restart": "nothing_kept", "compacted": "summarised", "memory": "memory",
               "tools": "tools", "recalled": "private", "cloud": "elsewhere",
               "imported": "imported", "unanswered": "nothing_kept"}
    if case == "credential":
        from agents.core.agent import Agent

        # A key that reached the prompt from somewhere else than the saved message.
        real = Agent.system_prompt
        monkeypatch.setattr(Agent, "system_prompt", lambda self: f"{real(self)}\nThe key is {SECRET}.")
    if case == "tools":
        talk.tools([])
    if case == "recalled":
        async def recalled(text):
            return [{"text": "The owner likes piers.", "source": "vector", "score": 0.9}]

        talk.use(recall_enabled=True)
        monkeypatch.setattr(talk.orch, "_recall_hits", recalled)
    if case == "cloud":
        talk.orch.llm_router._claude_available = True
        talk.answers["anthropic"] = lambda row: chain.claude_reply("Noted.")
    if case == "compacted":
        talk.use(context_compression=True, compression_max_tokens=200, context_window=20)
        for n in range(4):
            await talk.say(f"Number {n}. {LONG}")
    await talk.say(f"Write to ana@example.com. {LONG}" if case == "mail address" else f"The pier is long. {LONG}")
    parent = talk.sent[-1]
    if case == "imported":
        talk.orch.memory.conversation.sessions[talk.sid][-1].foreign_origin = "claude"
        await talk.say("And how wide?")
        assert "<untrusted-history-data" in _text(talk.sent[-1])
    if case == "unanswered":
        answer = talk.answers["lm-studio"]
        talk.answers["lm-studio"] = 500
        await talk.say("And how wide?")
        talk.answers["lm-studio"] = answer
    if case == "edited":
        talk.orch.memory.conversation.sessions[talk.sid][-2].content = "Taken back."
    if case == "other model":
        monkeypatch.setenv("JARVIS_AUX_ONESHOT_MODEL", "small-one")
    if case == "restart":
        side_fork.forget()
    if case == "memory":
        monkeypatch.setattr(type(talk.orch), "_living_core_memory_block", lambda self, freeze=True: "[core memory]\n- new")
    if case == "guest":                 # a conversation of the guest's own, which the owner wrote in last
        monkeypatch.setattr(type(talk.orch), "on_shared_session", lambda self: False)
        settings_db.put_category(slash_access.CATEGORY, {slash_access.KEY: {"*": {"dm": ["btw"], "group": ["btw"]}}})
        talk.sent.clear()
        here = _active_session.set(talk.sid)
        try:
            await talk.orch.commands.dispatch("/btw how long is the pier?", orch=talk.orch,
                                              principal=Principal(channel="web", sender="guest", admin=False))
        finally:
            _active_session.reset(here)
    else:
        await talk.say("/btw how long is the pier?")
    [side] = talk.sent
    assert side.provider == "lm-studio" and "tools" not in side.body
    assert case == "cloud" or not _text(side).startswith(_text(parent)[:200])
    assert _text(side).startswith("Conversation:\n")
    body = json.dumps(side.body)
    assert SECRET not in body and "ana@example.com" not in body
    assert "pier is long" not in body or case != "edited"
    said = prompt_prefix.last_side(talk.sid)
    assert (said["mode"], said["why"]) == ("transcript", reasons[case])
    assert said["same_tokens"] == 0 and "asked as a transcript" in context_quality.side_line(said)


async def test_while_a_message_is_being_answered_the_question_is_too_and_neither_disturbs_the_other(talk):
    await talk.say(f"The dog is called Rex. {LONG}")
    first = talk.sent[-1]
    started, go_on = asyncio.Event(), asyncio.Event()
    plain = talk.answers["lm-studio"]

    async def slow(row):
        if not _is_side(row):
            started.set()
            await go_on.wait()
            return chain.local_reply("The long answer.")
        return plain(row)

    talk.answers = {"lm-studio": slow}
    running = asyncio.create_task(talk.ask(message="Write the long answer."))
    await asyncio.wait_for(started.wait(), 10)
    before = await _state(talk)
    assert (await talk.ask(message="/btw what is the dog called?"))["said"] == "On the beside."
    side = talk.sent[-1]
    assert _text(side).startswith(_text(first)) and "user: Write the long answer." in _text(side)
    assert await _state(talk) == before and not running.done()
    go_on.set()
    assert (await asyncio.wait_for(running, 10))["said"] == "The long answer."
    said = [(turn["role"], turn["content"]) for turn in await talk.orch.memory.get_history(talk.sid)][-2:]
    assert said == [("user", "Write the long answer."), ("assistant", "The long answer.")]


@pytest.mark.parametrize("continued", [True, False])
async def test_an_answer_that_calls_a_tool_or_writes_markers_does_nothing(talk, monkeypatch, continued):
    from agents.core.tool_rpc import ToolRPCServer

    effect = []
    talk.tools(effect)
    if continued:                       # the tool loop is off for the message, on when the answer comes
        for backend in talk.clients:
            backend.supports_tools = False
    dispatched = []
    handle = ToolRPCServer.handle

    async def watched(self, *args, **kwargs):
        dispatched.append(args)
        return await handle(self, *args, **kwargs)

    monkeypatch.setattr(ToolRPCServer, "handle", watched)
    await talk.say(LONG)
    before = await _state(talk)
    for backend in talk.clients:
        backend.supports_tools = True
    call = {"id": "call-1", "type": "function", "function": {"name": "stamp", "arguments": "{}"}}
    markers = "[handoff:friday] [learn: stamp | step1 | stamp_it] The stamp is red."
    for content in ("", markers):
        talk.answers = {"lm-studio": lambda row, content=content: httpx.Response(200, json={"choices": [
            {"message": {"content": content, "tool_calls": [call]}, "finish_reason": "tool_calls"}]})}
        said = await talk.say("/btw stamp it now")
        assert len(talk.sent) == 1 and isinstance(said, str) and said
        assert "tools" not in talk.sent[0].body
        assert _text(talk.sent[0]).startswith("Conversation:\n") is not continued
    assert effect == dispatched == []
    assert await _state(talk) == before


async def test_the_kept_request_is_short_lived_and_prints_nothing(talk, monkeypatch):
    await talk.say(f"The word is petrichor. {LONG}")
    assert "petrichor" not in repr(side_fork._kept) and hub is not None
    number, _row = side_fork._kept[talk.sid]
    side_fork._expire(talk.sid, number - 1)         # the timer of an earlier request
    assert talk.sid in side_fork._kept
    side_fork._expire(talk.sid, number)
    assert talk.sid not in side_fork._kept
    await talk.say(LONG)
    monkeypatch.setattr(side_fork, "KEEP_SECONDS", 0.0)
    await talk.say("/btw and now?")
    assert (await talk.report())["why"] == "nothing_kept"


async def test_the_text_of_a_replaced_or_cleared_request_is_gone_and_not_held_by_its_timer(talk):
    def held():
        gc.collect()
        return sum(isinstance(thing, side_fork.Kept) for thing in gc.get_objects())

    assert held() == 0
    for n in range(3):
        await talk.say(f"The word is petrichor {n}. {LONG}")
    assert held() == 1
    await talk.orch.memory.conversation.clear(talk.sid)
    assert held() == 0
