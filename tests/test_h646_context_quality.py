"""H646: a long conversation is compared with what the model still reads of it, and a prompt that has
to be read anew has its reason, without a word of either being kept or logged.

Real chat routes over a real orchestrator with its history on disk; the model servers are in-process
transports under the real adapters (the rig of ``test_h374_provider_chain``). A restart is a second
orchestrator on the first one's data folder.
"""
import json
import logging
from pathlib import Path

import httpx
import pytest

from agents.core import context_quality, prompt_prefix, settings_db, side_fork
from agents.core.context_compressor import ContextCompressor
from tests import test_h374_provider_chain as chain
from tests.test_compaction_across_restart import _reader, _restart

hub, booted = chain.hub, chain.booted

#: What was said long ago, in the part of the conversation that no request shows word for word.
FACTS = ["The boiler engineer is called Marius Dobre.", "The gate code is 4471.",
         "Our flight leaves on 14 March at 16:30.", "The contract is saved as contract_v7.pdf.",
         "The invoice INV-20488 is not paid yet.", "The new fridge costs 1,249 EUR.",
         "The manual is at https://docs.example.com/boiler/manual.", "The plumber works for Aqua Nord.",
         "The meter showed 83.5 kWh.", "The key hangs in Cluj.", "The backup lives in /srv/backup/photos.",
         "The parcel number is RO93-77X."]
#: What a reply told of a tool's result; the saved conversation keeps the reply and the tool's name.
TOOL_ANSWERS = [("weather", "It will be 27 °C in Brasov on 2026-07-04."), ("file_read", "The report has 318 pages."),
                ("web_search", "The museum opens at 10:15."), ("kanban", "Card T-4410 is blocked.")]
DETAILS = ["Marius Dobre", "4471", "14 March", "16:30", "contract_v7.pdf", "INV-20488", "1,249 EUR",
           "https://docs.example.com/boiler/manual", "Aqua Nord", "83.5 kWh", "Cluj", "/srv/backup/photos",
           "RO93-77X"]
TOOL_DETAILS = ["27 °C", "Brasov", "2026-07-04", "318", "10:15", "T-4410"]
FILLER = "we went on talking about nothing in particular, the way people do when it rains, "




def _bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:       # a log of another hub of this process, closed while this test looked
        return b""

@pytest.fixture(autouse=True)
def nothing_kept():
    prompt_prefix.forget()
    side_fork.forget()
    yield
    prompt_prefix.forget()
    side_fork.forget()


async def _a_long_conversation(hub):  # noqa: F811
    """Sixty messages. Every detail is in the first forty-four, after a sentence of small talk."""
    for n in range(30):
        said = FACTS[n - 4] if 4 <= n < 4 + len(FACTS) else FILLER.strip(" ,") + "."
        tool, told = TOOL_ANSWERS[n - 16] if 16 <= n < 20 else (None, "")
        await hub.orch.memory.add_turn(hub.sid, "user", f"{FILLER * 3}and so on. {said}")
        await hub.orch.memory.add_turn(hub.sid, "assistant", f"{FILLER * 3}and so on. {told}".strip(), "steve",
                                       tools=[tool] if tool else None)


def _settings(hub, **more):  # noqa: F811
    settings_db.put_category("memory", {"context_compression": True, "compression_max_tokens": 1500,
                                        "context_window": 100, "session_titles": False, "recall_enabled": False,
                                        "core_enabled": False, **more})
    hub.orch.load_runtime_settings()


def _local(hub):  # noqa: F811
    hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False
    hub.answers = {"lm-studio": lambda row: chain.local_reply("Noted.", stream=row.stream)}


async def _meter(hub):  # noqa: F811
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app), base_url="http://testserver") as http:
        answer = await http.get(f"/sessions/{hub.sid}/context", headers={"X-Admin-Token": "owner-value"})
    assert answer.status_code == 200, answer.text
    return answer.json()


async def _ask(hub, message="What is still open?", path="/chat", **extra):  # noqa: F811
    hub.sent.clear()
    payload = await hub.ask(path=path, message=message, **extra)
    [request] = [row for row in hub.sent if row.provider != "ollama"] or hub.sent
    return payload["said"], json.dumps(request.body, ensure_ascii=False)


async def test_a_long_conversation_resumed_after_a_restart_keeps_its_facts_and_tool_results(
        hub, monkeypatch, tmp_path):  # noqa: F811
    import shutil

    _settings(hub)
    _local(hub)
    await _a_long_conversation(hub)
    assert await hub.orch.memory.conversation.settled(hub.sid)
    copy = tmp_path / "restarted"
    shutil.copytree(Path(hub.orch._h441_native_fixture_root.name), copy)
    orch = await _restart(hub, monkeypatch, copy)
    orch.load_runtime_settings()
    _local(hub)
    try:
        before = (await _meter(hub))["quality"]
        assert before["compared"] is None and "Nothing was sent" in before["says"]
        _said, sent = await _ask(hub, path="/chat/stream")
        assert "[summary of earlier conversation]" in sent, "older messages were compacted"
        assert sent.count(FILLER.strip()) < 60, "the conversation did not go as it is"
        missing = [detail for detail in [*DETAILS, *TOOL_DETAILS] if detail not in sent]
        assert missing == []
        assert "steve (used weather): It will be 27 °C in Brasov on 2026-07-04." in sent

        quality = (await _meter(hub))["quality"]
        compared = quality["compared"]
        assert compared["kept"] == compared["details"] >= len(DETAILS) + len(TOOL_DETAILS)
        assert compared["tool_kept"] == compared["tool_details"] >= len(TOOL_DETAILS)
        assert "was in the last request" in quality["says"]
        # The compaction's own row in the audit log has the count too, and the meter tells it.
        last = (await _meter(hub))["last_compaction"]
        assert last["details"] == last["details_kept"] > 0 and "stayed in the request" in last["words"]
    finally:
        orch.checkpoints.close()


async def test_details_that_did_not_survive_are_counted_and_the_way_out_works(hub, monkeypatch):  # noqa: F811
    """The control: a digest that keeps no details. The comparison has to notice."""
    _settings(hub)
    _local(hub)
    await _a_long_conversation(hub)
    whole = ContextCompressor._fallback_digest
    monkeypatch.setattr(ContextCompressor, "_fallback_digest", lambda self, older, facts=0: whole(self, older))
    _said, sent = await _ask(hub)
    lost = [detail for detail in [*DETAILS, *TOOL_DETAILS] if detail not in sent]
    assert len(lost) > 12
    quality = (await _meter(hub))["quality"]
    compared = quality["compared"]
    assert compared["details"] - compared["kept"] == len(lost)
    assert compared["tool_details"] - compared["tool_kept"] == len([d for d in TOOL_DETAILS if d in lost])
    assert "a larger budget keeps more of them" in quality["says"]
    assert not any(detail in json.dumps(quality, ensure_ascii=False) for detail in DETAILS)
    # As it says: with a larger budget the messages go word for word.
    settings_db.put_category("memory", {"compression_max_tokens": 12_000})
    hub.orch.load_runtime_settings()
    await _ask(hub)
    compared = (await _meter(hub))["quality"]["compared"]
    assert compared["kept"] == compared["details"]


async def test_with_the_shipped_settings_the_report_says_which_messages_do_not_go_and_how_to_send_them(
        hub):  # noqa: F811
    _settings(hub, context_compression=False, context_window=6)
    _local(hub)
    await _a_long_conversation(hub)
    _said, sent = await _ask(hub)
    assert "4471" not in sent
    quality = (await _meter(hub))["quality"]
    assert quality["compared"]["kept"] < quality["compared"]["details"]
    assert "The latest 6 messages go with a request and 56 older ones do not" in quality["says"]
    said, _ = (await hub.ask(message="/context"))["said"], None
    assert "Earlier details:" in said and "raise Context window (turns)" in said
    settings_db.put_category("memory", {"context_window": 100})
    hub.orch.load_runtime_settings()
    await _ask(hub)
    compared = (await _meter(hub))["quality"]["compared"]
    assert compared["kept"] == compared["details"]


# ── why a prompt had to be read again ────────────────────────────────────────────

CANARY = "zebra-canary-90125"


async def _reason(hub, **how):  # noqa: F811
    await _ask(hub, **how)
    return (await _meter(hub))["quality"]["request"]


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_what_made_a_prompt_be_read_again_is_named_and_no_word_of_it_is_kept(
        hub, monkeypatch, caplog, path):  # noqa: F811
    _settings(hub, context_compression=False, context_window=8)
    _local(hub)
    caplog.set_level(logging.DEBUG)
    runtime = {"text": "[state: all fine]"}
    monkeypatch.setattr(type(hub.orch), "_runtime_state_block", lambda self: runtime["text"])
    said = {"message": f"{FILLER}{CANARY}. {FILLER * 8}", "path": path}      # past the 40 characters a turn's own log line shows
    first = await _reason(hub, **said)
    assert (first["changed"], first["same_tokens"]) == ("first", 0)

    # The same agent, model and instructions: only the conversation grew.
    second = await _reason(hub, path=path)
    assert second["changed"] == "none" and "Everything before your new message was the same" in second["says"]
    third = await _reason(hub, path=path)
    assert third["changed"] == "none"
    # The first message is in the history of both, so both begin alike to beyond it.
    assert second["same_tokens"] < third["same_tokens"] < third["prompt_tokens"]

    runtime["text"] = "[state: the disk is nearly full]"
    changed = await _reason(hub, path=path)
    assert changed["changed"] == "runtime" and changed["same_tokens"] < third["same_tokens"]

    agent = hub.orch.agents["steve"]
    monkeypatch.setattr(agent, "system_prompt", lambda: "You are another Steve.")
    persona = await _reason(hub, path=path)
    assert (persona["changed"], persona["same_tokens"]) == ("identity", 0)

    hub.orch.llm_router._local_model = "second"
    model = await _reason(hub, path=path)
    assert (model["changed"], model["same_tokens"], model["model"]) == ("model", 0, "second")

    for n in range(2):          # more than the eight latest messages: the first ones leave
        await _ask(hub, path=path, message=f"And number {n}? {FILLER * 6}")
    assert (await _meter(hub))["quality"]["request"]["changed"] == "window"

    settings_db.put_category("memory", {"context_compression": True, "compression_max_tokens": 200})
    hub.orch.load_runtime_settings()
    assert (await _reason(hub, path=path))["changed"] == "summary"

    kept = prompt_prefix.last_request(hub.sid)
    meter = await _meter(hub)
    for text in (repr(kept), repr(prompt_prefix._sessions), json.dumps(meter), caplog.text):
        assert CANARY not in text
    logs = [path for path in Path(hub.orch._h441_native_fixture_root.name).parent.rglob("*audit*") if path.is_file()]
    assert all(CANARY.encode() not in _bytes(path) for path in logs)
    # Nor does any mark say anything to somebody who guesses the words: the key is this process's own.
    import hashlib

    guess = hashlib.blake2b(CANARY.encode(), digest_size=8).digest()
    assert guess not in {mark for *_place, mark in kept.parts} | set(kept.rows)


async def test_midnight_and_a_changed_tool_list_are_named_in_a_tool_turn(hub, monkeypatch):  # noqa: F811
    from agents.core.agent_runtime import AgentToolRuntime

    _settings(hub, context_compression=False)
    _local(hub)
    server = _reader()
    for backend in hub.clients:
        backend.supports_tools = True
    agent = hub.orch.agents["steve"]
    agent.tool_runtime = AgentToolRuntime(server, enabled=lambda: True)
    await _ask(hub)
    assert (await _reason(hub))["changed"] == "none"

    async def more(args):
        return {}

    server.register_tool("one_more", more, description="One more tool.", input_schema={"type": "object"})
    tools = await _reason(hub)
    assert (tools["changed"], tools["same_tokens"]) == ("tools", 0)

    # The date line is the only thing that is new the day after.
    system = "You are Steve.\n\nConversation started: Monday, December 21, 2026 (Europe/Bucharest)"
    today = "\n\nToday's date (as of the last context rebuild): Tuesday, December 22, 2026"
    prompt_prefix.note_built("steve", (), "", "hello")
    for text, reason in ((system, "first"), (system, "none"), (system + today, "date")):
        await prompt_prefix.observe("midnight", "steve", model="m", backend=None, system=text, prompt="hello")
        assert prompt_prefix.last_request("midnight").result["changed"] == reason


async def test_a_cloud_model_that_was_given_only_the_message_is_not_called_forgetful(hub):  # noqa: F811
    _settings(hub, context_compression=False, context_window=100)
    hub.answers = {"anthropic": lambda row: chain.claude_reply("Noted.")}
    await hub.orch.memory.add_turn(hub.sid, "user", FACTS[0])
    _said, sent = await _ask(hub)
    assert "Marius" not in sent
    quality = (await _meter(hub))["quality"]
    assert quality["compared"]["kept"] < quality["compared"]["details"]
    assert "a cloud model gets your message, and earlier ones only where you choose" in quality["says"]


async def test_a_job_that_runs_beside_the_conversation_is_not_taken_for_its_last_request(hub):  # noqa: F811
    from agents.core.autonomy import jobs_guard

    _settings(hub, context_compression=False)
    _local(hub)
    await _ask(hub)
    mine = prompt_prefix.last_request(hub.sid)
    assert mine is not None
    job = jobs_guard._JOB_TURN.set("job-1")
    try:
        await hub.orch.handle_input("The job's own text.", channel="scheduler", agent_override="steve",
                                    session_id=hub.sid)
    finally:
        jobs_guard._JOB_TURN.reset(job)
    assert "The job's own text." in json.dumps(hub.sent[-1].body), "it ran"
    await hub.orch.agents["steve"].generate_response(
        hub.orch.llm_router._backend, "first", "A sub-agent's text.", "Another system.", 64, 0.2, session_id=hub.sid)
    assert prompt_prefix.last_request(hub.sid) is mine


async def test_the_servers_own_cache_count_stands_beside_the_estimate(hub):  # noqa: F811
    _settings(hub, context_compression=False)
    _local(hub)

    def reply(row):
        usage = {"prompt_tokens": 900, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 640}}
        return httpx.Response(200, json={"choices": [{"message": {"content": "Noted."}, "finish_reason": "stop"}],
                                         "usage": usage})

    hub.answers = {"lm-studio": reply}
    request = await _reason(hub)
    assert (request["provider_tokens"], request["cached_tokens"]) == (900, 640)
    assert "counted 900 tokens and had 640 of them in its cache" in (await hub.ask(message="/context"))["said"]


async def test_the_way_to_read_a_whole_tool_result_outlives_its_fold(hub, tmp_path):  # noqa: F811
    from agents.core.agent_runtime import AgentToolRuntime
    from agents.core.memory import turn_tools
    from agents.core.tool_result_store import ToolResultStore
    from agents.core.tool_rpc import ToolRPCServer

    _settings(hub, context_compression=False)
    _local(hub)

    run = ["first"]

    async def read_part(args):
        if run[0] == "second":
            turn_tools.mark_private()           # as a tool that reads the owner's notes does
        return {"part": args.get("n"), "text": f"{run[0]}: " + "a line of the report " * 260}

    server = ToolRPCServer()
    server.register_tool("file_read", read_part, description="Read a file.", input_schema={"type": "object"})
    server.register_tool("read_part", read_part, description="Read one part.", input_schema={
        "type": "object", "properties": {"n": {"type": "integer"}}})
    for backend in hub.clients:
        backend.supports_tools = True
    hub.orch.agents["steve"].set_checkpoint_manager(hub.orch.checkpoints)
    hub.orch.agents["steve"].tool_runtime = AgentToolRuntime(
        server, enabled=lambda: True, context_budget_tokens=lambda: 5000, result_store=ToolResultStore(tmp_path / "kept"))

    def model(row):
        rounds = sum(message["role"] == "tool" for message in row.body["messages"])
        if rounds == 4:
            return chain.local_reply("All read.", stream=row.stream)
        call = {"id": f"part-{rounds}", "type": "function",
                "function": {"name": "read_part", "arguments": json.dumps({"n": rounds})}}
        return httpx.Response(200, json={"choices": [{"message": {"content": "", "tool_calls": [call]},
                                                      "finish_reason": "tool_calls"}]})

    hub.answers = {"lm-studio": model}
    assert (await hub.ask(message="Read all four parts."))["said"] == "All read."
    results = [message["content"] for message in hub.sent[-1].body["messages"] if message["role"] == "tool"]
    folded = [json.loads(result) for result in results if "TOOL RESULT COMPACTED" in result]
    assert folded and all(len(result.encode()) <= 512 for result in results if "COMPACTED" in result)
    for row in folded:
        path = Path(row["read_with"]["arguments"]["path"])
        assert row["read_with"]["tool"] == "file_read" and "a line of the report" in path.read_text(encoding="utf-8")
    assert (await _meter(hub))["quality"]["tool_results"] == {"folded": len(folded), "readable": len(folded)}

    # A turn that read private notes leaves no copy of a result, and the report does not say it did.
    run[0] = "second"
    assert (await hub.ask(message="Read them once more."))["said"] == "All read."
    report = (await _meter(hub))["quality"]["tool_results"]
    assert report["folded"] > 0 == report["readable"]
    assert not any("second" in path.read_text(encoding="utf-8") for path in (tmp_path / "kept").iterdir())


async def test_the_rolling_summary_looks_for_details_away_from_the_event_loop(hub, monkeypatch):  # noqa: F811
    import threading

    _settings(hub, context_compression=True, compression_micro_compact=True)
    _local(hub)
    where, real = [], ContextCompressor.micro_summary

    def watched(self, *args, **kwargs):
        where.append(threading.current_thread())
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ContextCompressor, "micro_summary", watched)
    for n in range(4):
        await _ask(hub, message=f"Message {n}. {FILLER}")
    assert where and threading.main_thread() not in where


async def test_a_cleared_conversation_leaves_nothing_behind(hub):  # noqa: F811
    _settings(hub, context_compression=False)
    _local(hub)
    await _ask(hub)
    assert prompt_prefix.last_request(hub.sid) is not None and hub.sid in side_fork._kept
    await hub.orch.memory.conversation.clear(hub.sid)
    assert prompt_prefix.last_request(hub.sid) is None and hub.sid not in side_fork._kept


def test_a_hostile_message_costs_no_more_than_a_long_one():
    import time

    for text in ("a1-" * 40_000, "_-" * 60_000, "/a" * 60_000, "a." * 60_000, "1," * 60_000, "Aa " * 40_000,
                 "https://" * 15_000, "0" * 120_000):
        started = time.process_time()
        context_quality.details(text)
        assert time.process_time() - started < 2, text[:8]
