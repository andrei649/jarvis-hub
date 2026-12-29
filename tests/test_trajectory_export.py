"""H652 — a full turn (system, prompt, tool calls, tool results, reply) saved per session
and exported as ShareGPT through ``GET /sessions/{id}/trajectories`` and
``nerva sessions export <id> --sharegpt``.

Offline: a scripted tool-turn backend and a real ToolRPC server and runtime.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
from types import SimpleNamespace

import pytest

from agents.core import trajectory
from agents.core.agent import Agent
from agents.core.agent_runtime import AgentToolRuntime
from agents.core.llm.request_context import session_scope
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from agents.core.tool_rpc import ToolRPCServer

SECRET = "sk-ant-api03-" + "A" * 40


@pytest.fixture(autouse=True)
def data_home(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv(trajectory.ENV_FLAG, "1")
    return tmp_path


class _ScriptedBackend:
    supports_tools = True
    then_silent = False

    def __init__(self, turns):
        self.turns = list(turns)

    async def generate_tool_turn(self, **kwargs):
        if not self.turns and self.then_silent:
            await asyncio.Event().wait()
        return self.turns.pop(0)


def _server():
    server = ToolRPCServer()

    async def echo(args):
        return {"echo": args["value"]}

    server.register_tool("echo", echo, description="Echo one value.", input_schema={
        "type": "object", "properties": {"value": {"type": "string"}},
        "required": ["value"], "additionalProperties": False})
    return server


def _tool_turns(value="hi"):
    raw = json.dumps({"value": value})
    return [
        ToolTurn(content="let me echo", tool_calls=(ToolCall(id="call-1", name="echo", raw_arguments=raw,
                                                             arguments={"value": value}),),
                 finish_reason="tool_calls"),
        ToolTurn(content="Echo completed", finish_reason="stop"),
    ]


def _agent(turns):
    agent = Agent("jarvis", {"name": "Jarvis"})
    agent.tool_runtime = AgentToolRuntime(_server(), enabled=lambda: True)
    return agent, _ScriptedBackend(turns)


async def _ask(agent, backend, *, session="sess-1", prompt="echo hi"):
    return await agent.generate_response(backend=backend, model="local-model", prompt=prompt,
                                         system="You are Jarvis.", max_tokens=256, temperature=0.2,
                                         session_id=session)


# ── capture ──────────────────────────────────────────────────────────────────


async def test_a_tool_turn_is_saved_whole_with_calls_results_and_reply():
    agent, backend = _agent(_tool_turns())
    assert await _ask(agent, backend) == "Echo completed"

    [record] = trajectory.load("sess-1")
    assert record["agent_id"] == "jarvis" and record["model"] == "local-model"
    assert record["prompt"] == "echo hi"
    assert record["system"].startswith("You are Jarvis.")  # the guided system the loop sent
    assistant, tool = record["steps"]
    assert assistant["role"] == "assistant" and assistant["content"] == "let me echo"
    assert assistant["tool_calls"] == [{"id": "call-1", "name": "echo", "arguments": '{"value": "hi"}'}]
    assert tool["role"] == "tool" and tool["tool_call_id"] == "call-1" and tool["name"] == "echo"
    assert json.loads(tool["content"])["result"] == {"echo": "hi"}
    assert record["reply"] == "Echo completed"
    assert record["exit_reason"] == "model_response" and record["completed"] is True


async def test_capture_is_off_by_default(monkeypatch):
    monkeypatch.delenv(trajectory.ENV_FLAG)
    agent, backend = _agent(_tool_turns())
    assert await _ask(agent, backend) == "Echo completed"
    assert trajectory.load("sess-1") == []
    assert not trajectory.path_for("sess-1").exists()


async def test_a_plain_turn_is_saved_as_system_human_gpt():
    class _Text:
        async def generate(self, **kwargs):
            return "plain answer"

    agent = Agent("jarvis", {"name": "Jarvis"})
    agent.tool_runtime = None
    answer = await agent.generate_response(backend=_Text(), model="m", prompt="hello", system="sys",
                                           max_tokens=64, temperature=0.1, session_id="sess-2")
    assert answer == "plain answer"
    [record] = trajectory.load("sess-2")
    assert record["steps"] == [] and record["reply"] == "plain answer" and record["completed"] is True
    assert [m["from"] for m in trajectory.to_sharegpt(record)["conversations"]] == ["system", "human", "gpt"]


async def test_a_degraded_plain_reply_is_saved_as_not_completed():
    class _Down:
        async def generate(self, **kwargs):
            return "⚠️ the local model is unavailable"

    agent = Agent("jarvis", {"name": "Jarvis"})
    agent.tool_runtime = None
    await agent.generate_response(backend=_Down(), model="m", prompt="hello", system="sys",
                                  max_tokens=64, temperature=0.1, session_id="sess-3")
    [record] = trajectory.load("sess-3")
    assert record["completed"] is False and record["exit_reason"] == "degraded"
    assert trajectory.export("sess-3", completed_only=True) == []


_LM_STUDIO_FAILURE = "⚠️ The local LM Studio model hit an error and couldn't answer. Check the server log."


@pytest.mark.parametrize("failure", ["gemini", "lm-studio"])
async def test_a_degraded_tool_loop_reply_is_saved_as_not_completed(failure):
    # A tool-capable adapter that fails returns its degraded reply as a ToolTurn with no
    # tool calls; the loop records its normal model_response exit, which must not win.
    from agents.core.llm.gemini import GEMINI_DEGRADED_REPLY

    reply = GEMINI_DEGRADED_REPLY if failure == "gemini" else _LM_STUDIO_FAILURE
    agent, backend = _agent([ToolTurn(content=reply)])
    assert await _ask(agent, backend, session="sess-5") == reply
    [record] = trajectory.load("sess-5")
    assert record["completed"] is False and record["exit_reason"] == "degraded"
    assert trajectory.export("sess-5", completed_only=True) == []


@pytest.mark.parametrize("answer", ['["a", "b"] are the files.', "[1] Paris"])
async def test_a_bracketed_tool_loop_answer_stays_completed(answer):
    # Only a backend's fixed failure reply is degraded — a real answer that happens to
    # open with "[" (a JSON array, a citation list) is still a completed trajectory.
    agent, backend = _agent([ToolTurn(content=answer)])
    assert await _ask(agent, backend, session="sess-6") == answer
    [record] = trajectory.load("sess-6")
    assert record["completed"] is True and record["exit_reason"] == "model_response"
    assert len(trajectory.export("sess-6", completed_only=True)) == 1


async def test_a_turn_without_a_session_writes_nothing(data_home):
    with trajectory.capture(agent_id="a", model="m", system="s", prompt="p") as rec:
        rec.finish("no session bound")
    with pytest.raises(RuntimeError), trajectory.capture(agent_id="a", model="m", system="s", prompt="p"):
        raise RuntimeError("no session bound")
    assert not trajectory.trajectory_dir().exists()


# ── a turn that did not finish ───────────────────────────────────────────────


def _call(call_id, name, arguments):
    return ToolCall(id=call_id, name=name, raw_arguments=json.dumps(arguments), arguments=arguments)


def _slow_server(started):
    server = _server()

    async def wait(args):
        started.set()
        await asyncio.Event().wait()

    server.register_tool("wait", wait, description="Never answers.",
                         input_schema={"type": "object", "properties": {}, "additionalProperties": False})
    return server


def _echo_then_wait():
    return [
        ToolTurn(content="echo first", tool_calls=(_call("call-1", "echo", {"value": "hi"}),),
                 finish_reason="tool_calls"),
        ToolTurn(content="now wait", tool_calls=(_call("call-2", "wait", {}),), finish_reason="tool_calls"),
    ]


def _assert_echo_then_unanswered_wait(record):
    """One answered call with its result, then one the model never got a result for."""
    first, result, second = record["steps"]
    assert first["tool_calls"] == [{"id": "call-1", "name": "echo", "arguments": '{"value": "hi"}'}]
    assert (result["role"], result["tool_call_id"], result["name"]) == ("tool", "call-1", "echo")
    assert json.loads(result["content"])["result"] == {"echo": "hi"}
    assert second["content"] == "now wait"
    assert second["tool_calls"] == [{"id": "call-2", "name": "wait", "arguments": "{}", "unanswered": True}]


def _assert_echo_then_a_wait_that_was_stopped(record):
    """H416: the hanging tool is stopped while the answer still has time, and the model is told."""
    assert [step["role"] for step in record["steps"][:4]] == ["assistant", "tool", "assistant", "tool"]
    assert json.loads(record["steps"][3]["content"])["reason"] == "tool_timeout"


def _hub(tmp_path, monkeypatch, server, turns):
    """The real orchestrator with one agent on the real tool loop and a scripted model."""
    from tests.test_h026_skill_bundles import _hub as hub

    orch, _ = hub(tmp_path, monkeypatch)
    backend = _ScriptedBackend(turns)
    orch.llm_router.select_backend = lambda aid, prompt: (backend, "m", "local")
    orch.agents["athena"].tool_runtime = AgentToolRuntime(server, enabled=lambda: True)
    return orch


@pytest.mark.parametrize("stream", [False, True])
async def test_a_finished_and_a_stopped_turn_are_saved_with_their_outcome_and_tool_entries(
        tmp_path, monkeypatch, stream):
    from agents.core import turn_interrupts
    from tests.test_h026_skill_bundles import _say

    started = asyncio.Event()
    orch = _hub(tmp_path, monkeypatch, _slow_server(started), [*_tool_turns(), *_echo_then_wait()])
    reply, _ = await _say(orch, "echo hi", stream=stream)
    assert reply.endswith("Echo completed")

    async def stopped():
        with turn_interrupts.track("owner", "s"):      # as /chat registers the turn Stop names
            await _say(orch, "echo, then wait", stream=stream)

    turn = asyncio.create_task(stopped())
    await asyncio.wait_for(started.wait(), 10)
    assert turn_interrupts.interrupt("owner", "s") == 1
    with pytest.raises(asyncio.CancelledError):        # the Stop still reaches the caller
        await turn

    done, cut = trajectory.load("s")
    assert done["completed"] is True and done["exit_reason"] == "model_response"
    assert done["reply"] == "Echo completed"
    assert done["steps"][0]["tool_calls"] == [{"id": "call-1", "name": "echo", "arguments": '{"value": "hi"}'}]
    assert done["steps"][1]["name"] == "echo" and done["steps"][1]["tool_call_id"] == "call-1"
    assert cut["completed"] is False and cut["exit_reason"] == "interrupted" and cut["reply"] is None
    assert "echo, then wait" in cut["prompt"]
    _assert_echo_then_unanswered_wait(cut)

    client = _client(monkeypatch)
    rows = client.get("/sessions/s/trajectories").json()["trajectories"]
    assert [(row["completed"], row["exit_reason"], row["unanswered_tool_calls"]) for row in rows] == [
        (True, "model_response", []), (False, "interrupted", ["call-2"])]
    # No answer is invented: the row ends on the call the turn was stopped in.
    assert [m["from"] for m in rows[1]["conversations"]] == ["system", "human", "gpt", "tool", "gpt"]
    assert '"name": "wait"' in rows[1]["conversations"][-1]["value"]
    sft = client.get("/sessions/s/trajectories", params={"format": "messages"}).json()["trajectories"][1]
    assert sft["messages"][-1]["tool_calls"][0]["id"] == "call-2" and sft["unanswered_tool_calls"] == ["call-2"]
    for fmt in trajectory.FORMATS:
        kept = client.get("/sessions/s/trajectories", params={"format": fmt, "completed_only": "true"}).json()
        assert [row["id"] for row in kept["trajectories"]] == [done["id"]]


async def test_a_turn_cut_by_the_hubs_time_limit_says_deadline_not_interrupted(tmp_path, monkeypatch):
    from tests.test_h026_skill_bundles import _say

    orch = _hub(tmp_path, monkeypatch, _server(), [])

    async def hangs(**_kwargs):                         # also where the tool loop cannot end by itself
        await asyncio.Event().wait()

    orch.agents["athena"].tool_runtime.run = hangs
    orch._agent_call_timeout = lambda **_: (0.5, "flat")
    reply, _ = await _say(orch, "echo, then wait")
    assert "timeout" in reply
    [record] = trajectory.load("s")
    assert record["completed"] is False and record["exit_reason"] == "deadline"


async def test_a_turn_that_hits_the_loops_own_time_limit_keeps_its_steps():
    agent, backend = _agent(_echo_then_wait())
    backend.then_silent = True
    agent.tool_runtime = AgentToolRuntime(_slow_server(asyncio.Event()), enabled=lambda: True, max_wall_seconds=1.0)
    reply = await _ask(agent, backend)
    [record] = trajectory.load("sess-1")
    assert record["completed"] is False and record["exit_reason"] == "deadline" and record["reply"] == reply
    _assert_echo_then_a_wait_that_was_stopped(record)
    assert trajectory.export("sess-1", completed_only=True) == []


async def test_a_turn_that_hits_its_step_limit_keeps_every_answered_call():
    turns = [ToolTurn(content="", tool_calls=(_call(f"call-{n}", "echo", {"value": str(n)}),),
                      finish_reason="tool_calls") for n in range(1, 4)]
    agent, backend = _agent(turns)
    agent.tool_runtime = AgentToolRuntime(_server(), enabled=lambda: True, max_iterations=lambda: 2)
    await _ask(agent, backend)
    [record] = trajectory.load("sess-1")
    assert record["completed"] is False and record["exit_reason"] == "iteration_limit"
    # H416: then the note that asks for the last word, which this model answers with another call.
    assert [step["role"] for step in record["steps"]] == ["assistant", "tool"] * 2 + ["user"]
    assert not any("unanswered" in call for step in record["steps"] for call in step.get("tool_calls", []))
    [row] = trajectory.export("sess-1")
    assert row["unanswered_tool_calls"] == []
    assert trajectory.export("sess-1", completed_only=True) == []


async def test_a_turn_that_ends_in_an_error_is_saved_with_the_steps_it_reached():
    class _Fails(_ScriptedBackend):
        async def generate_tool_turn(self, **kwargs):
            if not self.turns:
                raise RuntimeError("provider down")
            return await super().generate_tool_turn(**kwargs)

    agent, _ = _agent([])
    with pytest.raises(RuntimeError, match="provider down"):
        await _ask(agent, _Fails(_tool_turns()[:1]))
    [record] = trajectory.load("sess-1")
    assert record["completed"] is False and record["exit_reason"] == "error" and record["reply"] is None
    assert [step["role"] for step in record["steps"]] == ["assistant", "tool"]
    assert "provider down" not in trajectory.path_for("sess-1").read_text(encoding="utf-8")


async def test_a_stop_after_the_model_answered_is_not_a_completed_turn():
    # The loop already reported model_response; the reply never reached the owner.
    agent, backend = _agent(_tool_turns())

    async def dropped(_text):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await agent.generate_response(backend=backend, model="m", prompt="echo hi", system="s", max_tokens=64,
                                      temperature=0.1, session_id="sess-1", on_token=dropped)
    [record] = trajectory.load("sess-1")
    assert record["completed"] is False and record["exit_reason"] == "interrupted"


@pytest.mark.parametrize("exc", [asyncio.CancelledError, RuntimeError])
def test_a_private_turn_that_does_not_finish_writes_nothing(exc):
    from agents.core.memory import turn_tools

    turn_tools.begin()
    try:
        with pytest.raises(exc), session_scope("sess-1"), \
                trajectory.capture(agent_id="frigga", model="m", system="s", prompt="p"):
            trajectory.note_message({"role": "user", "content": "before the private read"})
            turn_tools.mark_private()
            trajectory.suppress_current()
            raise exc
    finally:
        turn_tools.end()
    assert not trajectory.trajectory_dir().exists()


def test_an_answered_call_whose_result_did_not_fit_the_record_is_not_called_unanswered(monkeypatch):
    monkeypatch.setattr(trajectory, "MAX_STEPS", 1)
    with session_scope("sess-1"), trajectory.capture(agent_id="a", model="m", system="s", prompt="p") as rec:
        trajectory.note_message({"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "function": {"name": "echo", "arguments": "{}"}}]})
        trajectory.note_message({"role": "tool", "tool_call_id": "c1", "content": "{}"})
        rec.finish("done")
    [record] = trajectory.load("sess-1")
    assert record["dropped_steps"] == 1 and "unanswered" not in record["steps"][0]["tool_calls"][0]


async def test_secrets_are_redacted_and_text_is_bounded(monkeypatch):
    monkeypatch.setattr(trajectory, "MAX_TEXT_CHARS", 200)
    agent, backend = _agent(_tool_turns(value=SECRET))
    await _ask(agent, backend, prompt=f"use key {SECRET} " + "x" * 500)
    raw = trajectory.path_for("sess-1").read_text()
    assert SECRET not in raw
    [record] = trajectory.load("sess-1")
    assert "truncated" in record["prompt"] and len(record["prompt"]) < 260


def test_a_full_session_file_stops_growing(monkeypatch):
    monkeypatch.setattr(trajectory, "MAX_SESSION_BYTES", 600)
    for _ in range(5):
        with session_scope("sess-5"), trajectory.capture(agent_id="a", model="m", system="s", prompt="p") as rec:
            rec.finish("r" * 100)
    size = trajectory.path_for("sess-5").stat().st_size
    assert size <= 600 and len(trajectory.load("sess-5")) >= 1
    assert all(line.endswith("}") for line in trajectory.path_for("sess-5").read_text().splitlines())


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_trajectory_files_are_owner_only_from_birth(monkeypatch):
    seen: list[int] = []
    real_write = os.write

    def spy(fd, data):
        seen.append(os.fstat(fd).st_mode & 0o777)
        return real_write(fd, data)

    monkeypatch.setattr(os, "write", spy)
    old = os.umask(0o022)
    try:
        with session_scope("sess-perm"), trajectory.capture(agent_id="a", model="m", system="s", prompt="p") as rec:
            rec.finish("r")
    finally:
        os.umask(old)
    path = trajectory.path_for("sess-perm")
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert seen and all(mode == 0o600 for mode in seen)  # no window: 0600 before any byte lands


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_an_existing_world_readable_trajectory_file_is_narrowed():
    path = trajectory.path_for("sess-old")
    path.parent.mkdir(parents=True, mode=0o755)
    path.parent.chmod(0o755)
    path.write_text("")
    path.chmod(0o644)
    with session_scope("sess-old"), trajectory.capture(agent_id="a", model="m", system="s", prompt="p") as rec:
        rec.finish("r")
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert len(trajectory.load("sess-old")) == 1


def test_trajectory_files_are_written_in_binary_mode(monkeypatch):
    # Windows opens a low-level fd in text mode unless O_BINARY is passed, turning every
    # "\n" into "\r\n": CRLF on disk and one byte per line past the MAX_SESSION_BYTES check.
    monkeypatch.setattr(os, "O_BINARY", 0x8000, raising=False)
    flags_seen: list[int] = []
    real_open = os.open

    def spy(path, flags, *args, **kwargs):
        flags_seen.append(flags)
        return real_open(path, flags & ~0x8000 if os.name == "posix" else flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", spy)
    with session_scope("sess-bin"), trajectory.capture(agent_id="a", model="m", system="s", prompt="p") as rec:
        rec.finish("r")
    monkeypatch.setattr(os, "open", real_open)
    assert flags_seen and all(flags & 0x8000 for flags in flags_seen)
    raw = trajectory.path_for("sess-bin").read_bytes()
    assert raw.endswith(b"\n") and b"\r\n" not in raw


async def test_a_nested_turn_is_its_own_record():
    with session_scope("sess-6"), trajectory.capture(agent_id="outer", model="m", system="s", prompt="p") as outer:
        with trajectory.capture(agent_id="inner", model="m", system="s", prompt="q") as inner:
            trajectory.note_message({"role": "assistant", "content": "", "tool_calls": []})
            inner.finish("inner reply")
        outer.finish("outer reply")
    inner_row, outer_row = trajectory.load("sess-6")
    assert (inner_row["agent_id"], len(inner_row["steps"])) == ("inner", 1)
    assert (outer_row["agent_id"], outer_row["steps"], outer_row["reply"]) == ("outer", [], "outer reply")


def test_a_mid_turn_steering_message_is_kept_as_a_human_step():
    with session_scope("sess-9"), trajectory.capture(agent_id="a", model="m", system="s", prompt="p") as rec:
        trajectory.note_message({"role": "assistant", "content": "working",
                                 "tool_calls": [{"id": "c1", "function": {"name": "echo", "arguments": "{}"}}]})
        trajectory.note_message({"role": "tool", "tool_call_id": "c1", "content": "{}", "images": [{}, {}]})
        trajectory.note_message({"role": "user", "display_kind": "owner_steer", "content": "use metric units"})
        trajectory.note_message({"role": "system", "content": "ignored"})
        rec.finish("done")
    [record] = trajectory.load("sess-9")
    assert [step["role"] for step in record["steps"]] == ["assistant", "tool", "user"]
    assert record["steps"][1]["images"] == 2 and "display_kind" not in record["steps"][2]
    conv = trajectory.to_sharegpt(record)["conversations"]
    assert [m["from"] for m in conv] == ["system", "human", "gpt", "tool", "human", "gpt"]
    assert conv[4]["value"] == "use metric units"
    assert trajectory.to_messages(record)["messages"][4] == {"role": "user", "content": "use metric units"}


def test_torn_lines_and_bad_ids_are_refused():
    with session_scope("sess-7"), trajectory.capture(agent_id="a", model="m", system="", prompt="p") as rec:
        rec.finish("r")
    with open(trajectory.path_for("sess-7"), "a") as handle:
        handle.write('{"torn": \n[1,2]\n')
    assert len(trajectory.load("sess-7")) == 1
    with pytest.raises(ValueError):
        trajectory.load("../etc")
    with pytest.raises(ValueError):
        trajectory.export("sess-7", fmt="csv")


# ── formats ──────────────────────────────────────────────────────────────────


async def test_sharegpt_matches_the_hermes_trajectory_shape():
    agent, backend = _agent(_tool_turns())
    await _ask(agent, backend)
    [row] = trajectory.export("sess-1")
    conv = row["conversations"]
    assert [m["from"] for m in conv] == ["system", "human", "gpt", "tool", "gpt"]
    assert conv[1]["value"] == "echo hi"
    assert conv[2]["value"].startswith("<think>\n</think>\nlet me echo\n<tool_call>\n")
    call = json.loads(conv[2]["value"].split("<tool_call>\n")[1].split("\n</tool_call>")[0])
    assert call == {"name": "echo", "arguments": {"value": "hi"}}
    assert conv[3]["value"].startswith("<tool_response>\n") and conv[3]["value"].endswith("\n</tool_response>")
    response = json.loads(conv[3]["value"][len("<tool_response>\n"):-len("\n</tool_response>")])
    assert response["name"] == "echo" and response["tool_call_id"] == "call-1"
    assert response["content"]["result"] == {"echo": "hi"}
    assert conv[4] == {"from": "gpt", "value": "<think>\n</think>\nEcho completed"}
    assert row["session_id"] == "sess-1" and row["completed"] is True and row["timestamp"]


async def test_messages_format_keeps_tool_calls_for_sft():
    agent, backend = _agent(_tool_turns())
    await _ask(agent, backend)
    [row] = trajectory.export("sess-1", fmt="messages")
    roles = [m["role"] for m in row["messages"]]
    assert roles == ["system", "user", "assistant", "tool", "assistant"]
    assert row["messages"][2]["tool_calls"][0]["function"] == {"name": "echo", "arguments": '{"value": "hi"}'}
    assert row["messages"][3]["tool_call_id"] == "call-1"


# ── the offered tools (review r2) ────────────────────────────────────────────


async def test_the_offered_tool_definitions_are_saved_and_exported():
    """A tool-calling row without the tool definitions teaches the model to call tools it
    was never shown: Hermes puts them in the system turn as a ``<tools>`` block."""
    agent, backend = _agent(_tool_turns())
    await _ask(agent, backend)
    [record] = trajectory.load("sess-1")
    [echo] = record["tools"]
    assert echo["name"] == "echo" and echo["description"] == "Echo one value."
    assert echo["parameters"]["properties"] == {"value": {"type": "string"}}

    [row] = trajectory.export("sess-1")
    system = row["conversations"][0]
    assert system["from"] == "system" and system["value"].startswith("You are Jarvis.")
    block = system["value"].split("<tools>\n")[1].split("\n</tools>")[0]
    assert json.loads(block) == [{"name": "echo", "description": "Echo one value.",
                                  "parameters": echo["parameters"], "required": None}]

    [sft] = trajectory.export("sess-1", fmt="messages")
    assert sft["tools"] == [{"type": "function", "function": {
        "name": "echo", "description": "Echo one value.", "parameters": echo["parameters"]}}]


def test_a_row_with_tools_and_no_system_prompt_still_gets_a_system_turn():
    record = {"system": "", "prompt": "p", "steps": [], "reply": "r",
              "tools": [{"name": "x", "description": "d", "parameters": {"type": "object"}}]}
    conv = trajectory.to_sharegpt(record)["conversations"]
    assert conv[0]["from"] == "system" and "<tools>\n" in conv[0]["value"]
    # A v1 row written before tools were captured exports as "no tools", not a crash.
    old = {"system": "s", "prompt": "p", "steps": [], "reply": "r"}
    assert "<tools>" not in trajectory.to_sharegpt(old)["conversations"][0]["value"]
    assert trajectory.to_messages(old)["tools"] == []


async def test_a_tool_offer_refreshed_mid_turn_is_reflected(monkeypatch):
    """H672 refreshes the offer at a compaction fold; a tool approved mid-turn must
    have its definition in the row, and the ones offered earlier stay."""
    from agents.core import agent_runtime

    monkeypatch.setattr(agent_runtime, "estimate_messages",
                        lambda messages: sum(len(str(m.get("content", ""))) for m in messages) // 4)
    server = ToolRPCServer()
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}}

    async def blob(args):
        return {"blob": "y" * 4_000, "n": args.get("n")}

    async def late(args):
        return {"late": True}

    server.register_tool("blob", blob, description="Return a large payload.", input_schema=schema)

    class _Backend:
        supports_tools = True

        def __init__(self):
            self.n = 0
            self.offers = []

        async def generate_tool_turn(self, **kwargs):
            self.n += 1
            self.offers.append([tool.name for tool in kwargs["tools"]])
            if self.n == 3:
                server.register_tool("late", late, description="Approved mid-turn.", input_schema=schema)
            if self.n <= 3:
                return ToolTurn(tool_calls=(ToolCall(id=f"c{self.n}", name="blob", raw_arguments=json.dumps({"n": self.n}),
                                                     arguments={"n": self.n}),), finish_reason="tool_calls")
            return ToolTurn(content="done", finish_reason="stop")

    backend = _Backend()
    agent = Agent("jarvis", {"name": "Jarvis"})
    agent.tool_runtime = AgentToolRuntime(server, enabled=lambda: True, context_budget_tokens=lambda: 2_400,
                                          compaction_keep_recent=1)
    assert await _ask(agent, backend) == "done"
    assert backend.offers[0] == ["blob"] and "late" in backend.offers[-1]  # the refresh happened
    [record] = trajectory.load("sess-1")
    assert sorted(tool["name"] for tool in record["tools"]) == ["blob", "late"]


# ── Hermes shape details (review r2) ─────────────────────────────────────────


def test_parallel_tool_results_share_one_tool_turn_and_every_gpt_turn_has_a_think_block():
    record = {"system": "s", "prompt": "p", "reply": "final", "steps": [
        {"role": "assistant", "content": "two at once", "tool_calls": [
            {"id": "a", "name": "x", "arguments": "{}"}, {"id": "b", "name": "y", "arguments": "{}"}]},
        {"role": "tool", "tool_call_id": "a", "name": "x", "content": '{"ok": 1}'},
        {"role": "tool", "tool_call_id": "b", "name": "y", "content": '{"ok": 2}'},
    ]}
    conv = trajectory.to_sharegpt(record)["conversations"]
    assert [m["from"] for m in conv] == ["system", "human", "gpt", "tool", "gpt"]
    assert conv[3]["value"].count("<tool_response>") == 2
    assert conv[3]["value"].startswith("<tool_response>\n") and "</tool_response>\n<tool_response>" in conv[3]["value"]
    assert all(m["value"].startswith("<think>\n</think>\n") for m in conv if m["from"] == "gpt")
    assert conv[-1]["value"] == "<think>\n</think>\nfinal"
    # The OpenAI rows keep one message per result: tool_call_id pairs them.
    assert [m["role"] for m in trajectory.to_messages(record)["messages"]].count("tool") == 2


async def test_a_plain_turn_saves_the_steering_text_the_model_actually_read():
    """The tool-less path folds pending steering into the prompt it sends; the saved
    human turn must be that prompt, not the one before the fold."""
    from agents.core.steering import steering_scope
    from agents.core.subagents import SteerChannel, SteerMessage

    sent = {}

    class _Text:
        async def generate(self, **kwargs):
            sent["prompt"] = kwargs["prompt"]
            return "steered answer"

    channel = SteerChannel("child-1")
    channel.push(SteerMessage("child-1", "use metric units", "user"))
    agent = Agent("jarvis", {"name": "Jarvis"})
    agent.tool_runtime = None
    with steering_scope(channel, agent_id="jarvis"):
        await agent.generate_response(backend=_Text(), model="m", prompt="how far is it", system="sys",
                                      max_tokens=64, temperature=0.1, session_id="sess-10")
    assert "use metric units" in sent["prompt"]
    [record] = trajectory.load("sess-10")
    assert record["prompt"] == sent["prompt"]
    conv = trajectory.export("sess-10")[0]["conversations"]
    assert "use metric units" in conv[1]["value"]


def test_redaction_runs_on_bounded_text(monkeypatch):
    seen = []
    trajectory._scrub("warm up")
    real = trajectory._redactor.redact_text
    monkeypatch.setattr(trajectory._redactor, "redact_text", lambda text: seen.append(len(text)) or real(text))
    monkeypatch.setattr(trajectory, "MAX_TEXT_CHARS", 100)
    out = trajectory._scrub("z" * 1_000_000)
    assert seen and max(seen) < 10_000
    assert out.startswith("z" * 100) and "truncated 999900 chars" in out
    # A secret inside the kept text is still redacted.
    assert SECRET not in trajectory._scrub("a" * 50 + SECRET + "b" * 1_000)


def test_a_full_warning_is_logged_again_once_the_file_was_removed(monkeypatch, caplog):
    monkeypatch.setattr(trajectory, "MAX_SESSION_BYTES", 700)

    def turn():
        with session_scope("sess-11"), trajectory.capture(agent_id="a", model="m", system="s", prompt="p") as rec:
            rec.finish("r" * 200)

    with caplog.at_level("WARNING", logger="jarvis.trajectory"):
        turn()
        turn()
        trajectory.path_for("sess-11").unlink()  # e.g. forget-me wiped the directory
        turn()
        turn()
    assert sum("is full" in r.getMessage() for r in caplog.records) == 2


# ── route ────────────────────────────────────────────────────────────────────


def _client(monkeypatch, *, admin=True):
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.routers import _deps

    if admin:
        monkeypatch.setitem(web.app.dependency_overrides, _deps.admin_guard, lambda: None)
    else:
        monkeypatch.delitem(web.app.dependency_overrides, _deps.admin_guard, raising=False)
    return TestClient(web.app)


async def test_the_route_exports_sharegpt_and_jsonl(monkeypatch):
    agent, backend = _agent(_tool_turns())
    await _ask(agent, backend)
    client = _client(monkeypatch)
    got = client.get("/sessions/sess-1/trajectories")
    body = got.json()
    assert got.status_code == 200 and "no-store" in got.headers["Cache-Control"]
    assert body["format"] == "sharegpt" and body["count"] == 1 and body["capture_enabled"] is True
    assert body["trajectories"][0]["conversations"][-1] == {"from": "gpt", "value": "<think>\n</think>\nEcho completed"}
    lines = client.get("/sessions/sess-1/trajectories", params={"jsonl": "true", "format": "messages"})
    assert lines.headers["content-type"].startswith("application/x-ndjson")
    assert json.loads(lines.text.splitlines()[0])["messages"][-1]["content"] == "Echo completed"
    assert client.get("/sessions/bad%20id/trajectories").status_code == 400
    assert client.get("/sessions/sess-1/trajectories", params={"format": "csv"}).status_code == 400
    empty = client.get("/sessions/nobody/trajectories").json()
    assert empty["count"] == 0 and empty["trajectories"] == []
    assert _client(monkeypatch, admin=False).get("/sessions/sess-1/trajectories").status_code in (401, 403)


def test_the_route_is_admin_only():
    from agents.core.routers import sessions as route

    [r] = [r for r in route.router.routes if r.path == "/sessions/{session_id}/trajectories"]
    assert [d.call.__name__ for d in r.dependant.dependencies] == ["admin_guard"]


async def test_a_permanent_session_delete_removes_the_trajectory_file():
    from agents.core import session_archive

    with session_scope("sess-8"), trajectory.capture(agent_id="a", model="m", system="", prompt="p") as rec:
        rec.finish("r")
    files = session_archive._files("sess-8", None)
    assert files["trajectory"] == trajectory.path_for("sess-8")
    record = session_archive.collect("sess-8", checkpoints=None, todos=None)
    assert record["trajectory"][0]["reply"] == "r"
    removed = session_archive._delete_traces("sess-8", None, files)
    assert removed["trajectory"] is True and not trajectory.path_for("sess-8").exists()


def test_forget_me_purges_the_trajectory_directory():
    from agents.core import data_purge

    assert "trajectories" not in data_purge.KEEP_DIRS
    assert trajectory.trajectory_dir().name == "trajectories"


# ── CLI ──────────────────────────────────────────────────────────────────────


def _ctx(reply, asked):
    class _Client:
        def get(self, path):
            asked.append(path)
            return reply

    out, err = io.StringIO(), io.StringIO()
    return SimpleNamespace(client=lambda: _Client(), out=out, err=err,
                           say=lambda text="": out.write(text + "\n"), dump=lambda data: None)


def test_the_cli_writes_sharegpt_jsonl_to_a_file(tmp_path):
    from agents.cli import nerva

    asked: list[str] = []
    ctx = _ctx({"format": "sharegpt", "count": 1, "capture_enabled": True,
                "trajectories": [{"conversations": [{"from": "human", "value": "hi"}]}]}, asked)
    out = tmp_path / "out.jsonl"
    ns = nerva.build_parser().parse_args(["sessions", "export", "sess-1", "--sharegpt", "--completed-only",
                                          "-o", str(out)])
    assert nerva.cmd_sessions(ns, ctx) == nerva.EXIT_OK
    assert asked == ["/sessions/sess-1/trajectories?format=sharegpt&completed_only=true"]
    assert [json.loads(line) for line in out.read_text().splitlines()] == [
        {"conversations": [{"from": "human", "value": "hi"}]}]
    assert ctx.out.getvalue() == "" and "1 trajectory" in ctx.err.getvalue()


def test_the_cli_streams_jsonl_to_stdout_and_says_when_capture_is_off():
    from agents.cli import nerva

    asked: list[str] = []
    ctx = _ctx({"format": "messages", "count": 0, "capture_enabled": False, "trajectories": []}, asked)
    ns = nerva.build_parser().parse_args(["sessions", "export", "sess-1", "--format", "messages"])
    assert nerva.cmd_sessions(ns, ctx) == nerva.EXIT_OK
    assert asked == ["/sessions/sess-1/trajectories?format=messages"]
    assert ctx.out.getvalue() == ""
    assert trajectory.ENV_FLAG in ctx.err.getvalue()

    rows = {"format": "sharegpt", "count": 2, "capture_enabled": True,
            "trajectories": [{"conversations": []}, {"conversations": [{"from": "gpt", "value": "x"}]}]}
    ctx = _ctx(rows, asked)
    ns = nerva.build_parser().parse_args(["sessions", "export", "sess-1"])
    assert nerva.cmd_sessions(ns, ctx) == nerva.EXIT_OK
    assert [json.loads(line) for line in ctx.out.getvalue().splitlines()] == rows["trajectories"]
