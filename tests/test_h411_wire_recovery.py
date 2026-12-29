"""H411 — message hygiene and wire-level recovery in the tool loop.

What a provider sends back is untrusted wire data, and a tool call can have an effect
that must not happen twice. Every case below drives the real ``AgentToolRuntime`` with a
side-effecting tool that records each time it really ran:

* malformed calls (JSON cut off mid-object, Python ``None``/``True``, a trailing comma)
  never reach a handler: each is answered ``bad_tool_arguments``, the valid call beside
  them runs once, and the model's corrected retry runs once;
* a call a provider sends twice in one response (same id, tool and arguments: a stream
  or proxy replay) runs once and the transcript lists it once;
* a missing call id, or one the provider already used in this turn (Gemini's
  OpenAI-compatible layer numbers its calls "0" in every response), is replaced by a
  runtime id before anything keys on it: each call runs once, each result answers its
  own call (image parts included), the trail never shows two calls under one id and the
  next request carries no duplicate tool ids;
* an earlier response that arrives again (a proxy or gateway that repeats itself) runs
  nothing again: a call under an id made for that one call is answered "already answered"
  and the turn goes on; a counter id is no such proof, so there the call runs;
* a dropped copy's trail row is keyed by the call that ran, with the provider's own id
  in ``provider_call_id``: no row carries an empty id (which opens a tool card that
  never finishes) or an id another call of the turn holds, and a call reached through
  the tool-search bridge is named by its real tool in every row;
* a provider refusing the next request as too large (HTTP 413) runs no tool again:
  with images attached they are detached and the request is sent once more; without,
  the turn ends with the provider's error.
"""

from __future__ import annotations

import base64
import json
import sys
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.agent_runtime import AgentToolRuntime
from agents.core.llm.anthropic import ClaudeBackend
from agents.core.llm.tool_protocol import ToolTurn, parse_openai_tool_calls
from agents.core.security import bind_guardrails
from agents.core.security.guardrails import GuardrailsEngine
from agents.core.tool_rpc import ToolContent, ToolRPCServer
from agents.core.tool_search import TOOL_CALL_NAME

MODEL = "claude-sonnet-4-5"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}}}


def _server(effects: list) -> ToolRPCServer:
    """``bump`` changes something; ``snap`` changes something and returns an image whose
    last byte is its ``n``, so a test can tell whose image a result carries."""
    server = ToolRPCServer()

    async def bump(args):
        effects.append(("bump", dict(args)))
        return {"n": args.get("n")}

    async def snap(args):
        effects.append(("snap", dict(args)))
        mark = bytes([int(args.get("n", 0)) % 256])
        return ToolContent([ToolContent.text(f"shot {args.get('n')}"),
                            ToolContent.image(PNG_SIGNATURE + mark * 24, "image/png")])

    server.register_tool("bump", bump, description="bump", input_schema=_SCHEMA)
    server.register_tool("snap", snap, description="snap", input_schema=_SCHEMA)
    return server


def _raw(call_id, name: str, arguments) -> dict:
    """One provider-shaped call; *arguments* is the wire text, or an object to encode."""
    text = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": text}}


def _wire(*raw_calls) -> ToolTurn:
    """A model step through the one fail-closed parser every backend's calls cross."""
    return ToolTurn(tool_calls=parse_openai_tool_calls(list(raw_calls)), finish_reason="tool_calls")


class _Backend:
    supports_tools = True

    def __init__(self, *turns, images: bool = False):
        self.turns = list(turns)
        self.requests: list[list[dict]] = []
        self.supports_tool_result_images = images

    async def generate_tool_turn(self, *, messages, **_kwargs):
        self.requests.append(json.loads(json.dumps(messages)))
        if self.turns:
            return self.turns.pop(0)
        return ToolTurn(content="done", finish_reason="stop")


async def _run(backend, effects: list, events: list) -> str:
    runtime = AgentToolRuntime(_server(effects), enabled=lambda: True, max_iterations=lambda: 8)
    return await runtime.run(agent_id="nerva", backend=backend, model="m", prompt="p", system="s",
                             max_tokens=64, temperature=0.1, event_sink=events.append)


def _assistant_call_ids(request: list[dict]) -> list[str]:
    return [call["id"] for message in request if message.get("role") == "assistant"
            for call in message.get("tool_calls") or ()]


def _tool_results(request: list[dict]) -> list[tuple[str, dict]]:
    return [(message["tool_call_id"], json.loads(message["content"]))
            for message in request if message.get("role") == "tool"]


# ── malformed calls ──────────────────────────────────────────────────────────

async def test_malformed_calls_never_run_and_the_corrected_retry_runs_once():
    effects, events = [], []
    backend = _Backend(
        _wire(_raw("m1", "bump", '{"n": 1'),                  # cut off mid-object
              _raw("m2", "bump", "{'n': None, 'x': True}"),   # Python literals, not JSON
              _raw("m3", "bump", '{"n": 3,}'),                # trailing comma
              _raw("ok", "bump", {"n": 4})),
        _wire(_raw("fix", "bump", {"n": 1})),
    )
    assert await _run(backend, effects, events) == "done"
    # Only the valid call and the corrected retry ever reached the tool, once each.
    assert effects == [("bump", {"n": 4}), ("bump", {"n": 1})]
    answered = _tool_results(backend.requests[1])
    assert [call_id for call_id, _ in answered] == ["m1", "m2", "m3", "ok"]
    assert [body["reason"] for _, body in answered[:3]] == ["bad_tool_arguments"] * 3
    assert answered[3][1]["result"] == {"n": 4}
    final = _tool_results(backend.requests[2])
    assert [call_id for call_id, _ in final] == ["m1", "m2", "m3", "ok", "fix"]
    assert final[-1][1]["result"] == {"n": 1}
    assert [e["status"] for e in events if e["event"] == "tool_failed"] == ["bad_tool_arguments"] * 3


# ── a call replayed inside one response ──────────────────────────────────────

async def test_a_call_sent_twice_in_one_response_runs_once_and_is_recorded_once():
    effects, events = [], []
    replayed = _raw("call_9", "bump", {"n": 7, "m": 1})
    reserialized = _raw("call_9", "bump", '{"m":1,"n":7}')   # same call, other key order
    backend = _Backend(_wire(replayed, dict(replayed), reserialized))
    assert await _run(backend, effects, events) == "done"
    assert effects == [("bump", {"n": 7, "m": 1})]
    request = backend.requests[1]
    assert _assistant_call_ids(request) == ["call_9"]
    assert [call_id for call_id, _ in _tool_results(request)] == ["call_9"]
    dropped = [e for e in events if e["event"] == "tool_call_duplicate_dropped"]
    assert [(e["call_id"], e["same_as"], e["provider_call_id"]) for e in dropped] == [
        ("call_9", "call_9", "call_9")] * 2
    assert [e["call_id"] for e in events if e["event"] == "tool_requested"] == ["call_9"]


async def test_one_id_on_two_different_calls_runs_both_under_distinct_ids():
    effects, events = [], []
    backend = _Backend(_wire(_raw("dup", "bump", {"n": 1}), _raw("dup", "bump", {"n": 2})))
    assert await _run(backend, effects, events) == "done"
    assert effects == [("bump", {"n": 1}), ("bump", {"n": 2})]
    request = backend.requests[1]
    ids = _assistant_call_ids(request)
    assert ids[0] == "dup" and len(set(ids)) == 2
    answered = _tool_results(request)
    assert [call_id for call_id, _ in answered] == ids
    assert [body["result"] for _, body in answered] == [{"n": 1}, {"n": 2}]
    assert not any(e["event"] == "tool_call_duplicate_dropped" for e in events)


# ── call ids the provider reuses or leaves out ───────────────────────────────

async def test_a_call_id_reused_in_a_later_response_is_replaced_and_each_call_runs_once():
    # Gemini's OpenAI-compatible layer numbers its calls "0" in every response.
    effects, events = [], []
    backend = _Backend(_wire(_raw("0", "bump", {"n": 1})), _wire(_raw("0", "bump", {"n": 2})))
    assert await _run(backend, effects, events) == "done"
    assert effects == [("bump", {"n": 1}), ("bump", {"n": 2})]
    request = backend.requests[2]
    ids = _assistant_call_ids(request)
    assert ids[0] == "0" and len(ids) == 2 and len(set(ids)) == 2
    answered = _tool_results(request)
    assert [call_id for call_id, _ in answered] == ids
    assert [body["result"] for _, body in answered] == [{"n": 1}, {"n": 2}]
    rewritten = [e for e in events if e["event"] == "tool_call_id_rewritten"]
    assert [(e["provider_call_id"], e["call_id"], e["status"]) for e in rewritten] == [
        ("0", ids[1], "reused")]
    # The trail never shows two different calls under one id.
    assert [e["call_id"] for e in events if e["event"] == "tool_started"] == ids
    assert [e["call_id"] for e in events if e["event"] == "tool_result"] == ids


async def test_calls_without_ids_keep_their_own_results_and_images():
    effects, events = [], []
    backend = _Backend(_wire(_raw("", "snap", {"n": 1}), _raw("", "snap", {"n": 2})), images=True)
    assert await _run(backend, effects, events) == "done"
    assert effects == [("snap", {"n": 1}), ("snap", {"n": 2})]
    request = backend.requests[1]
    ids = _assistant_call_ids(request)
    assert len(ids) == 2 and all(ids) and len(set(ids)) == 2
    tool_rows = [message for message in request if message.get("role") == "tool"]
    assert [row["tool_call_id"] for row in tool_rows] == ids
    # Each result carries the image its own call made, and only that one.
    attached = [[base64.b64decode(image["data"])[-1] for image in row.get("images", [])]
                for row in tool_rows]
    assert attached == [[1], [2]]
    rewritten = [e for e in events if e["event"] == "tool_call_id_rewritten"]
    assert [(e["provider_call_id"], e["status"]) for e in rewritten] == [("", "missing")] * 2


# ── an earlier response that arrives again ───────────────────────────────────

_UNIQUE_IDS = ["toolu_01AbCdEf23", "call_9sYk2Lq7wXbN", "chatcmpl-tool-5b2f0c6e9d1a4f37",
               "365174485", "VvvODyxmT", "call_d5wg", "0195f3c2-8a11-7c30-b1d2-0a4e6f7a8b9c"]


@pytest.mark.parametrize("call_id", _UNIQUE_IDS)
async def test_a_whole_response_replayed_by_the_provider_runs_its_effect_once(call_id):
    effects, events = [], []
    first = _wire(_raw(call_id, "bump", {"n": 1, "m": 2}), _raw("", "snap", {"n": 5}))
    again = _wire(_raw(call_id, "bump", '{"m":2,"n":1}'))              # re-serialized on the way
    backend = _Backend(first, again, again, _wire(_raw("toolu_01Other999", "bump", {"n": 1, "m": 2})))
    assert await _run(backend, effects, events) == "done"
    # Two copies ran nothing; the model's own new call, with the same arguments, did run.
    assert effects == [("bump", {"n": 1, "m": 2}), ("snap", {"n": 5}), ("bump", {"n": 1, "m": 2})]
    request = backend.requests[-1]
    ids, answers = _assistant_call_ids(request), _tool_results(request)
    assert len(set(ids)) == 5 and [call for call, _ in answers] == ids
    for _call, body in answers[2:4]:
        assert (body["status"], body["same_as"]) == ("already_answered", call_id)
        assert "not run again" in body["notice"]
    copies = [e for e in events if e["event"] == "tool_call_duplicate_dropped"]
    assert [(e["call_id"], e["same_as"], e["provider_call_id"], e["status"]) for e in copies] == [
        (copy, call_id, call_id, "replayed") for copy in ids[2:4]]
    # The copy's card in the trail is closed, and never says it started.
    rows = _rows_by_call(events)
    assert all("tool_started" not in rows[copy] and "tool_result" in rows[copy] for copy in ids[2:4])


@pytest.mark.parametrize("call_id", ["0", "", "call_1", "functions.bump:0", "bump_2", "call_000007", "step2",
                                     "call_id", "tool_call"])
async def test_an_id_the_provider_gives_to_new_calls_too_does_not_stop_one(call_id):
    """Nothing tells a repeat from a new call here, and refusing the new call would lose it."""
    effects = []
    backend = _Backend(_wire(_raw(call_id, "bump", {"n": 1})), _wire(_raw(call_id, "bump", {"n": 1})))
    assert await _run(backend, effects, []) == "done"
    assert effects == [("bump", {"n": 1})] * 2


async def test_only_the_same_call_under_the_id_is_a_replay():
    effects = []
    backend = _Backend(_wire(_raw("toolu_01AbCdEf23", "bump", {"n": 1})),
                       _wire(_raw("toolu_01AbCdEf23", "bump", {"n": 2})),
                       _wire(_raw("toolu_01AbCdEf23", "snap", {"n": 1})))
    assert await _run(backend, effects, []) == "done"
    assert effects == [("bump", {"n": 1}), ("bump", {"n": 2}), ("snap", {"n": 1})]


async def test_a_replayed_malformed_call_still_never_runs_and_its_correction_does():
    effects = []
    broken = _wire(_raw("toolu_01AbCdEf23", "bump", '{"n": 1'))
    backend = _Backend(broken, broken, _wire(_raw("toolu_01AbCdEf23", "bump", {"n": 1})))
    assert await _run(backend, effects, []) == "done"
    assert effects == [("bump", {"n": 1})]
    reasons = [body.get("reason") for _, body in _tool_results(backend.requests[2])]
    assert reasons == ["bad_tool_arguments"] * 2        # neither was answered "already ran"


async def test_a_replayed_call_whose_first_run_failed_is_not_tried_again():
    """The tool may have acted before it failed; only a new call of the model asks again."""
    attempts = []
    server = ToolRPCServer()

    async def send(args):
        attempts.append(dict(args))
        raise RuntimeError("connection lost after the request was sent")

    server.register_tool("send", send, description="send", input_schema=_SCHEMA)
    call = _wire(_raw("toolu_01AbCdEf23", "send", {"n": 1}))
    backend = _Backend(call, call)
    runtime = AgentToolRuntime(server, enabled=lambda: True, max_iterations=lambda: 8)
    assert await runtime.run(agent_id="nerva", backend=backend, model="m", prompt="p", system="s",
                             max_tokens=64, temperature=0.1) == "done"
    assert attempts == [{"n": 1}]


async def test_a_replayed_response_does_not_use_up_the_turns_tool_cap():
    effects = []
    call = _wire(_raw("toolu_01AbCdEf23", "bump", {"n": 1}))
    backend = _Backend(call, call, _wire(_raw("toolu_01Other999", "bump", {"n": 2})))
    runtime = AgentToolRuntime(_server(effects), enabled=lambda: True, max_iterations=lambda: 8,
                               per_tool_limit=2)
    assert await runtime.run(agent_id="nerva", backend=backend, model="m", prompt="p", system="s",
                             max_tokens=64, temperature=0.1) == "done"
    assert effects == [("bump", {"n": 1}), ("bump", {"n": 2})]


async def test_a_replayed_bridged_call_runs_the_tool_it_reaches_once():
    effects, events = [], []
    server = ToolRPCServer()

    async def append(args):
        effects.append(dict(args))
        return {"appended": True}

    server.register_tool("mcp__notes__append", append, description="Append a line to a note.",
                         input_schema=_SCHEMA)
    bridged = _wire(_raw("toolu_01AbCdEf23", TOOL_CALL_NAME, {"name": "mcp__notes__append", "arguments": {"n": 3}}))
    runtime = AgentToolRuntime(server, enabled=lambda: True, max_iterations=lambda: 8,
                               tool_search=lambda: {"mode": "on"})
    assert await runtime.run(agent_id="nerva", backend=_Backend(bridged, bridged), model="m", prompt="p",
                             system="s", max_tokens=64, temperature=0.1, event_sink=events.append) == "done"
    assert effects == [{"n": 3}]
    (dropped,) = [e for e in events if e["event"] == "tool_call_duplicate_dropped"]
    assert dropped["tool"] == "mcp__notes__append"


async def test_a_signed_response_that_arrives_again_ends_the_turn_and_runs_nothing(monkeypatch):
    """A provider that signs its turns (``provider_replay``) cannot have the copy renamed."""
    from agents.core.llm.provider_replay import ProviderReplay

    monkeypatch.setattr(ProviderReplay, "check", lambda self, message: None)
    envelope = object.__new__(ProviderReplay)
    object.__setattr__(envelope, "items", ())
    monkeypatch.setattr(ProviderReplay, "__deepcopy__", lambda self, memo: self, raising=False)
    signed = replace(_wire(_raw("fc_01AbCdEf23", "bump", {"n": 1})), provider_replay=envelope)
    effects, backend = [], _Backend(signed, signed)
    backend.generate_tool_turn = _unserialized(backend)
    reply = await _run(backend, effects, [])
    assert effects == [("bump", {"n": 1})]
    assert "It ran once and was not repeated" in reply


def _unserialized(backend):
    async def generate_tool_turn(**_kwargs):
        return backend.turns.pop(0)
    return generate_tool_turn


# ── a dropped copy's trail row ───────────────────────────────────────────────

def _rows_by_call(events: list) -> dict[str, list[str]]:
    rows: dict[str, list[str]] = {}
    for event in events:
        if "call_id" in event:
            rows.setdefault(event["call_id"], []).append(event["event"])
    return rows


async def test_identical_calls_without_ids_run_once_and_every_row_names_the_call_that_ran():
    # A row under the provider's empty id would open a tool card of its own in the HUD,
    # one that never finishes: the dropped copy's row names the call that ran.
    effects, events = [], []
    backend = _Backend(_wire(_raw("", "bump", {"n": 5}), _raw("", "bump", {"n": 5})))
    assert await _run(backend, effects, events) == "done"
    assert effects == [("bump", {"n": 5})]
    request = backend.requests[1]
    (ran,) = _assistant_call_ids(request)
    assert ran and [call_id for call_id, _ in _tool_results(request)] == [ran]
    # Every row names that call, and the id is introduced before any row refers to it.
    assert _rows_by_call(events) == {ran: ["tool_call_id_rewritten", "tool_call_duplicate_dropped",
                                           "tool_requested", "tool_started", "tool_result"]}
    (dropped,) = [e for e in events if e["event"] == "tool_call_duplicate_dropped"]
    assert (dropped["same_as"], dropped["provider_call_id"]) == (ran, "")


async def test_a_copy_dropped_under_a_reused_id_is_recorded_under_the_call_that_ran():
    # Response 2 sends one call twice under "0", the id response 1's call already holds.
    effects, events = [], []
    backend = _Backend(_wire(_raw("0", "bump", {"n": 1})),
                       _wire(_raw("0", "bump", {"n": 2}), _raw("0", "bump", {"n": 2})))
    assert await _run(backend, effects, events) == "done"
    assert effects == [("bump", {"n": 1}), ("bump", {"n": 2})]
    request = backend.requests[2]
    first, second = _assistant_call_ids(request)
    assert first == "0" and second not in {"", "0"}
    assert [call_id for call_id, _ in _tool_results(request)] == [first, second]
    (dropped,) = [e for e in events if e["event"] == "tool_call_duplicate_dropped"]
    # Never "0": that id is response 1's call.
    assert dropped["call_id"] == dropped["same_as"] == second
    assert dropped["provider_call_id"] == "0"
    # Response 1's call keeps only its own rows; nothing of response 2 lands under "0".
    assert _rows_by_call(events) == {
        "0": ["tool_requested", "tool_started", "tool_result"],
        second: ["tool_call_id_rewritten", "tool_call_duplicate_dropped", "tool_requested",
                 "tool_started", "tool_result"],
    }


async def test_rows_for_a_bridged_call_name_the_real_tool_it_reached():
    # Through the tool-search bridge (G8) the transcript keeps the model's ``tool_call``
    # while the trail names the real tool; the H411 rows of that call do the same.
    effects, events = [], []
    server = ToolRPCServer()

    async def append(args):
        effects.append(("append", dict(args)))
        return {"appended": True}

    server.register_tool("mcp__notes__append", append, description="Append a line to a note.",
                         input_schema=_SCHEMA)
    bridged = _raw("", TOOL_CALL_NAME, {"name": "mcp__notes__append", "arguments": {"n": 3}})
    backend = _Backend(_wire(bridged, dict(bridged)))
    runtime = AgentToolRuntime(server, enabled=lambda: True, max_iterations=lambda: 8,
                               tool_search=lambda: {"mode": "on"})
    assert await runtime.run(agent_id="nerva", backend=backend, model="m", prompt="p", system="s",
                             max_tokens=64, temperature=0.1, event_sink=events.append) == "done"
    assert effects == [("append", {"n": 3})]
    request = backend.requests[1]
    (ran,) = _assistant_call_ids(request)
    assert [call["function"]["name"] for message in request if message.get("role") == "assistant"
            for call in message.get("tool_calls") or ()] == [TOOL_CALL_NAME]
    rows = [e for e in events if "call_id" in e]
    assert {(e["call_id"], e["tool"]) for e in rows} == {(ran, "mcp__notes__append")}
    assert [e["event"] for e in rows][:2] == ["tool_call_id_rewritten",
                                              "tool_call_duplicate_dropped"]


# ── a request the provider refuses as too large (HTTP 413) ───────────────────

def _claude(answer) -> tuple[ClaudeBackend, list[dict]]:
    """A real ClaudeBackend whose HTTP requests *answer* serves, numbered from 1."""
    sent: list[dict] = []

    def handler(request):
        sent.append(json.loads(request.content))
        return answer(len(sent))

    backend = ClaudeBackend("test-key", model=MODEL)
    backend.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return backend, sent


def _tool_use(name: str, arguments: dict) -> httpx.Response:
    return httpx.Response(200, json={"content": [{"type": "tool_use", "id": "toolu_1", "name": name,
                                                  "input": arguments}], "stop_reason": "tool_use"})


def _too_large() -> httpx.Response:
    return httpx.Response(413, json={"type": "error", "error": {
        "type": "request_too_large", "message": "Request exceeds the maximum allowed size"}})


def _text(text: str) -> httpx.Response:
    return httpx.Response(200, json={"content": [{"type": "text", "text": text}],
                                     "stop_reason": "end_turn"})


def _result_blocks(payload: dict) -> list[dict]:
    return [block for message in payload["messages"] if isinstance(message["content"], list)
            for block in message["content"] if block.get("type") == "tool_result"]


async def _run_claude(backend, effects: list, events: list) -> str:
    runtime = AgentToolRuntime(_server(effects), enabled=lambda: True)
    return await runtime.run(agent_id="nerva", backend=bind_guardrails(GuardrailsEngine(), backend),
                             model=MODEL, prompt="p", system="s", max_tokens=64, temperature=0.0,
                             event_sink=events.append)


async def test_a_413_on_an_image_request_resends_once_without_running_the_tool_again():
    effects, events = [], []
    backend, sent = _claude(lambda n: {1: _tool_use("snap", {"n": 1}), 2: _too_large()}.get(n)
                            or _text("saved"))
    assert await _run_claude(backend, effects, events) == "saved"
    assert effects == [("snap", {"n": 1})]
    assert len(sent) == 3
    (with_image,) = _result_blocks(sent[1])
    assert [part["type"] for part in with_image["content"]] == ["text", "image"]
    (resent,) = _result_blocks(sent[2])
    assert with_image["tool_use_id"] == resent["tool_use_id"] == "toolu_1"
    assert '"type": "image"' not in json.dumps(resent["content"])
    assert "provider_rejected" in json.dumps(resent["content"])
    assert [e["event"] for e in events].count("tool_started") == 1
    assert any(e["event"] == "tool_result_images_detached" for e in events)


async def test_a_413_without_images_ends_the_turn_without_running_the_tool_again():
    effects, events = [], []
    backend, sent = _claude(lambda n: _tool_use("bump", {"n": 1}) if n == 1 else _too_large())
    answer = await _run_claude(backend, effects, events)
    assert answer.startswith("[Claude API error:") and "413" in answer
    assert effects == [("bump", {"n": 1})]
    assert len(sent) == 2
    assert [e["event"] for e in events].count("tool_started") == 1
    assert not any(e["event"] == "tool_result_images_detached" for e in events)
