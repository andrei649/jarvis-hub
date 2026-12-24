"""H635: side tasks have their own ordered model lists, apart from the conversation's.

The lists are saved through the owner's routes and used by the tasks' real callers. The four
servers are in-process fakes under the adapters the hub really uses (``test_h374``), so the
egress ledger, the consent gate and the local-only rail all run.
"""
import asyncio
import io
import itertools
import json
import re

import httpx
import pytest

from agents.cli.nerva import Context, main
from agents.core import cost_tracker, managed_scope, orchestrator, settings_db
from agents.core.commands import Principal
from agents.core.llm import auxiliary_routes, auxiliary_text, data_handling, model_rests
from agents.core.llm.auxiliary_text import generate_local_auxiliary, run_oneshot
from agents.core.llm.base import LMStudioBackend, is_backend_failure_reply
from agents.core.llm.job_selection import SelectionError, selection_scope
from tests.test_h374_provider_chain import (  # noqa: F401 - the hub fixtures
    CLAUDE,
    CLAUDE_HOST,
    GEMINI,
    GEMINI_HOST,
    HAIKU,
    OLLAMA,
    booted,
    claude_reply,
    claude_row,
    gemini_reply,
    gemini_row,
    hub,
    local_reply,
    local_row,
)

URL = "/api/admin/local-fallbacks"
OWNER = {"X-Admin-Token": "owner-value"}
LOCAL_TASKS = tuple(auxiliary_routes.LOCAL_ONLY)


@pytest.fixture
async def desk(hub, monkeypatch, tmp_path):  # noqa: F811
    """The hub with titles on, the owner's settings routes, and Claude's data terms accepted."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "synthetic-anthropic")
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-gemini")
    monkeypatch.setattr(hub.web.app.state, "runtime_profile", ("default", "default"), raising=False)
    monkeypatch.setattr(data_handling, "_scope_key", lambda: b"synthetic-h635")
    monkeypatch.setattr(auxiliary_routes, "_LAST", {})
    monkeypatch.setattr(cost_tracker, "_store_path", lambda: tmp_path / "cost_usage.json")
    quiet = hub.orch.get_setting
    hub.orch.get_setting = lambda key, default=None: True if key == "memory.session_titles" else quiet(key, default)
    settings_db.put_category("llm", {"auxiliary_models": dict.fromkeys(auxiliary_text._TASKS, "side-a")})

    names = itertools.count()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app), base_url="http://testserver") as http:
        async def view(task="", **params):
            return (await http.get(URL, params={"task": task, **params}, headers=OWNER)).json()

        async def put(task, *rows, **flags):
            body = {"revision": (await view(task))["revision"], "rows": list(rows), "acknowledge_context": True, **flags}
            return await http.put(URL, params={"task": task}, json=body, headers=OWNER)

        async def save(task, *rows):
            answer = await put(task, *rows, acknowledge_cloud=True)
            assert answer.status_code == 200, answer.text
            return answer.json()

        async def chat(**kw):
            payload = await hub.ask(**kw)
            await asyncio.gather(*list(getattr(hub.orch, "_title_tasks", None) or ()))
            return payload

        async def fresh():
            """A conversation with an earlier turn and no title yet."""
            hub.sid = await hub.orch.memory.new_session(f"h635-{next(names)}")
            await hub.orch.memory.add_turn(hub.sid, "user", "PRIVATE_EARLIER_TURN")
            hub.sent.clear()

        async def begin(message="What is two plus two?", agent="steve"):
            """The first message of a new web chat, so the hub knows which agents read it."""
            hub.sent.clear()
            from agents.core.chat_cloud_history import WebTurn, web_turn

            hub.sid = f"h635-{next(names)}"
            owner = orchestrator.bind_turn_principal(Principal(channel="web", admin=True))
            try:
                with auxiliary_routes.own_message(message), web_turn(
                        WebTurn(message=message, session_id=hub.sid, agent=agent)):
                    await hub.orch.handle_input(message, channel="web", agent_override=agent, session_id=hub.sid)
            finally:
                orchestrator.reset_turn_principal(owner)
            await asyncio.gather(*list(getattr(hub.orch, "_title_tasks", None) or ()))

        hub.http, hub.view, hub.put, hub.save, hub.chat, hub.fresh, hub.begin = http, view, put, save, chat, fresh, begin
        hub.title = lambda: hub.orch.checkpoints.session_title(hub.sid)["title"]
        hub.answers = dict.fromkeys(("anthropic", "gemini", "lm-studio", "ollama"), 503)
        yield hub


def answers_as(**models):
    """A server that answers for *models* and is overloaded for every other one."""
    def serve(row):
        text = models.get(re.sub(r"\W", "_", row.model))
        if text is None:
            return httpx.Response(503)
        if row.provider == "ollama":
            return httpx.Response(200, json={"response": text, "done": True, "done_reason": "stop"})
        if row.provider == "gemini":
            return gemini_reply(text, stream=row.stream)
        return claude_reply(text) if row.provider == "anthropic" else local_reply(text, stream=row.stream)
    return serve


def local(model, **kw):
    return local_row(model, **kw)


async def test_a_title_uses_its_own_list_and_the_conversation_keeps_its_own(desk):
    await desk.save("", gemini_row())
    await desk.save("session_title", local("side-b"))
    assert (await desk.view())["rows"] == [gemini_row()]
    assert (await desk.view("session_title"))["rows"] == [local("side-b")]
    assert (await desk.view("query_rewrite"))["rows"] == []
    desk.answers = {"anthropic": 503, "gemini": lambda row: gemini_reply(stream=row.stream),
                    "lm-studio": answers_as(side_b="Adding small numbers")}
    await desk.fresh()
    assert (await desk.chat())["said"] == "gemini answer"
    assert desk.title() == "Adding small numbers"
    chat = [wire for wire in desk.wires() if wire[0] != "lm-studio"]
    side = [wire for wire in desk.wires() if wire[0] == "lm-studio"]
    assert chat == [("anthropic", CLAUDE), ("gemini", GEMINI)]
    assert side == [("lm-studio", "side-a"), ("lm-studio", "side-b")]
    assert {row.host for row in desk.sent if row.provider == "lm-studio"} == {"127.0.0.1"}
    # The receipt names the model that did it, and what each other one answered.
    last = (await desk.view("session_title"))["last"]
    assert (last["route"], last["provider"], last["model"]) == ("local", "lm-studio", "side-b")
    assert last["tried"] == [{"provider": "lm-studio", "model": "side-a", "reason": "HTTP 503"}]

    # The side model rests, so the next title does not wait for it.
    await desk.fresh()
    await desk.chat()
    assert [wire for wire in desk.wires() if wire[0] == "lm-studio"] == [("lm-studio", "side-b")]
    tried = (await desk.view("session_title"))["last"]["tried"]
    assert tried[0]["model"] == "side-a" and "resting until" in tried[0]["reason"]


# ── consent ───────────────────────────────────────────────────────────────────────

async def test_failover_never_carries_undisclosed_history(desk):
    """A web chat's earlier turns leave only with the owner's choice for one model. Neither
    list widens that: a fallback gets the message, and a summary of the chat stays here."""
    await desk.save("", gemini_row())
    for task in ("session_title", "compression"):
        await desk.save(task, claude_row())
    desk.answers = {"anthropic": 503, "gemini": lambda row: gemini_reply(stream=row.stream), "lm-studio": 503}
    assert (await desk.chat())["said"] == "gemini answer"          # this chat has an earlier turn
    sent = next(row for row in desk.sent if row.host == GEMINI_HOST)
    assert "What is two plus two?" in json.dumps(sent.body)
    assert "PRIVATE_EARLIER_TURN" not in json.dumps([row.body for row in desk.sent if row.host != "127.0.0.1"])
    model_rests.end()
    await desk.begin("PRIVATE_EARLIER_TURN")
    model_rests.end()
    desk.sent.clear()
    token = orchestrator._active_session.set(desk.sid)
    try:
        with pytest.raises(RuntimeError):
            await desk.orch._compression_summarizer()("user: PRIVATE_EARLIER_TURN")
    finally:
        orchestrator._active_session.reset(token)
    assert {provider for provider, _ in desk.wires()} == {"lm-studio"}
    assert "PRIVATE_EARLIER_TURN" not in json.dumps([row.body for row in desk.sent if row.host != "127.0.0.1"])
    tried = (await desk.view("compression"))["last"]["tried"]
    assert [row["provider"] for row in tried] == ["lm-studio", "anthropic"]
    assert tried[1]["reason"] == auxiliary_routes.HOLDS["web_history"]


async def test_a_title_moves_to_an_accepted_cloud_with_the_message_and_nothing_else(desk):
    await desk.save("session_title", claude_row())
    desk.answers = {"anthropic": answers_as(claude_haiku_4_5="Adding small numbers"), "lm-studio": 503}
    await desk.begin()
    assert desk.title() == "Adding small numbers"
    title = next(row for row in desk.sent if row.model == HAIKU)
    assert "What is two plus two?" in json.dumps(title.body) and [row.host for row in desk.sent].count(CLAUDE_HOST) == 2
    assert ("llm:anthropic", CLAUDE_HOST, True) in desk.ledger
    assert (await desk.view("session_title"))["last"]["route"] == "cloud"


async def test_a_cloud_row_waits_for_the_owners_word_on_the_providers_data_terms(desk):
    view = await desk.save("session_title", gemini_row(), local("side-b"))
    assert "data handling" in view["notes"][0] and view["notes"][1] == ""
    desk.answers = {"anthropic": lambda row: claude_reply(), "gemini": answers_as(gemini_2_5_flash="From the cloud"),
                    "lm-studio": answers_as(side_b="Adding small numbers")}
    await desk.begin()
    assert desk.title() == "Adding small numbers" and "gemini" not in {provider for provider, _ in desk.wires()}
    assert [row["provider"] for row in (await desk.view("session_title"))["last"]["tried"]] == ["lm-studio", "gemini"]
    # The data-terms panel lists the row's provider, and the word given there is enough.
    router = desk.orch.llm_router
    listed = next(row for row in data_handling.posture(router)["providers"] if row["provider"] == "gemini")
    data_handling.acknowledge(router, "gemini", True, listed["scope"], desk.orch.audit)
    model_rests.end()
    await desk.begin()
    assert (await desk.view("session_title"))["last"]["tried"] == [
        {"provider": "lm-studio", "model": "side-a", "reason": "HTTP 503"}]
    assert desk.title() == "From the cloud" and (await desk.view("session_title"))["notes"] == ["", ""]


async def test_a_provider_that_moved_to_another_host_gets_nothing(desk, monkeypatch):
    await desk.save("session_title", claude_row())
    monkeypatch.setattr(desk.clients[0], "_signed_base", "https://other.example", raising=False)
    await desk.begin()
    assert HAIKU not in {row.model for row in desk.sent}
    assert (await desk.view("session_title"))["last"]["tried"][-1]["reason"] == auxiliary_routes.HOLDS["address"]


async def test_a_cloud_call_that_may_still_run_is_not_sent_to_a_second_cloud(desk):
    settings_db.put_category("llm", {"auxiliary_routes": {"session_title": {"provider": "anthropic", "model": HAIKU}}})
    await desk.save("session_title", claude_row("claude-sonnet-4-5"), local("side-b"))

    def silent(row):
        if row.model == HAIKU:
            raise httpx.ReadTimeout("synthetic silence")
        return claude_reply("claude answer")

    desk.answers = {"anthropic": silent, "lm-studio": answers_as(side_b="Adding small numbers")}
    await desk.begin()
    assert desk.title() == "Adding small numbers"
    assert "claude-sonnet-4-5" not in {row.model for row in desk.sent}


# ── local-only roles ──────────────────────────────────────────────────────────────

async def test_a_task_that_reads_everything_cannot_be_given_a_cloud_row(desk):
    for task in LOCAL_TASKS:
        refused = await desk.put(task, claude_row(), acknowledge_cloud=True)
        assert refused.status_code == 422, task
        assert (await desk.view(task, include_models=True))["cloud"] == []
        assert settings_db.validate_category("llm", {"auxiliary_fallbacks": {task: [claude_row()]}})


def _force(lists):
    """Lists no door accepts, written straight into the store."""
    with settings_db.get_conn() as conn:
        conn.execute("UPDATE settings SET value=? WHERE category='llm' AND key='auxiliary_fallbacks'",
                     (json.dumps(lists),))
        conn.commit()


async def test_local_only_roles_have_no_way_out(desk):
    """Every local server is down and both clouds have keys, consent and rows."""
    await desk.save("", claude_row(), gemini_row())
    for task in auxiliary_routes.CLOUD_TASKS:
        await desk.save(task, claude_row())
    desk.answers = {"anthropic": lambda row: claude_reply(), "gemini": lambda row: gemini_reply(stream=row.stream),
                    "lm-studio": 503, "ollama": 503}
    for agent in ("frigga", "ultron", "howard"):
        await desk.fresh()
        await desk.chat(agent=agent)
        assert desk.wires() and {row.host for row in desk.sent} == {"127.0.0.1"}, agent
        await desk.begin(agent=agent)            # a new chat, whose title has a cloud row too
        assert desk.wires() and {row.host for row in desk.sent} == {"127.0.0.1"}, agent
        tried = (await desk.view("session_title"))["last"]["tried"]
        assert {"provider": "anthropic", "model": HAIKU, "reason": auxiliary_routes.HOLDS["agent_local"]} in tried
    desk.sent.clear()
    _force({task: [claude_row()] for task in auxiliary_text._TASKS})
    router = desk.orch.llm_router
    for task in auxiliary_text._TASKS:
        model_rests.end()
        try:
            said = await generate_local_auxiliary(router, task, system="s", prompt="PRIVATE", max_tokens=8, temperature=0)
        except RuntimeError:
            continue                      # the summary's own way to report a failure
        assert is_backend_failure_reply(said), task
    assert {row.host for row in desk.sent} == {"127.0.0.1"}


@pytest.mark.parametrize("hold", ["strict", "off", "guest"])
async def test_the_hubs_own_limits_hold_a_cloud_row(desk, monkeypatch, hold):
    await desk.save("session_title", claude_row())
    desk.answers["anthropic"] = lambda row: claude_reply()
    if hold == "strict":
        monkeypatch.setenv("JARVIS_STRICT_LOCAL", "1")
    elif hold == "off":
        settings_db.put_category("llm", {"cloud_fallback": "never"})
        desk.orch.llm_router._cloud_fallback_mode = "never"

    async def agents():
        return frozenset({"jarvis"})

    who = Principal(channel="telegram", sender="7", admin=False) if hold == "guest" else Principal(channel="web", admin=True)
    desk.sent.clear()
    with auxiliary_routes.own_message("Plan the trip"):
        said = await auxiliary_routes.generate_auxiliary(
            desk.orch.llm_router, "session_title", agents=agents, caller=auxiliary_routes.Caller(who), system="s",
            prompt=auxiliary_routes.background_prompt("session_title", "Plan the trip"), max_tokens=8, temperature=0)
    assert is_backend_failure_reply(said) and {row.host for row in desk.sent} == {"127.0.0.1"}


# ── the local order ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("task", auxiliary_text._TASKS)
async def test_every_task_moves_to_its_next_local_model_also_on_the_other_server(desk, task):
    settings_db.put_category("llm", {"auxiliary_fallbacks": {
        task: [local("side-b"), local("tiny:1b", provider="ollama", origin=OLLAMA)]}})
    desk.answers["ollama"] = answers_as(tiny_1b_local="a small answer")
    if task == "compression":       # it reads a stream
        desk.answers["ollama"] = lambda row: httpx.Response(200, text=json.dumps(
            {"response": "a small answer", "done": True, "done_reason": "stop"}) + "\n")
    said = await generate_local_auxiliary(desk.orch.llm_router, task, system="s", prompt="text", max_tokens=8,
                                          temperature=0)
    assert said == "a small answer"
    assert desk.wires() == [("lm-studio", "side-a"), ("lm-studio", "side-b"), ("ollama", "tiny:1b:local")]


@pytest.mark.parametrize(("failure", "asked"), [
    (httpx.Response(400), 1), (httpx.ReadTimeout("silence"), 1), (httpx.ConnectError("refused"), 2),
    (httpx.Response(429), 2),
    (httpx.Response(404, json={"error": {"message": "model 'side-a' not found"}}), 2)])
async def test_only_a_failure_that_produced_nothing_moves_on(desk, failure, asked):
    await desk.save("oneshot", local("side-b"))

    def serve(row):
        if row.model != "side-a":
            return local_reply("done")
        if isinstance(failure, Exception):
            raise failure
        return httpx.Response(failure.status_code, content=failure.content, headers=failure.headers)

    desk.answers["lm-studio"] = serve
    try:
        said = await run_oneshot(desk.orch.llm_router, "text", purpose="h635")
    except auxiliary_text.AuxiliaryBackendFailure:
        said = None
    assert said == (None if asked == 1 else "done") and len(desk.sent) == asked
    if asked == 2:                       # the one-shot record names the model that answered
        assert auxiliary_text.oneshot_usage()["h635"]["model"] == "side-b"
    if isinstance(failure, httpx.ReadTimeout):      # not asked twice for one text, nor first for the next
        desk.sent.clear()
        assert await run_oneshot(desk.orch.llm_router, "text", purpose="h635") == "done"
        assert [row.model for row in desk.sent] == ["side-b"]


async def test_a_streamed_side_answer_hides_the_first_failure_and_never_starts_twice(desk):
    await desk.save("oneshot", local("side-b"))
    seen = []
    desk.answers["lm-studio"] = answers_as(side_b="done")
    assert await run_oneshot(desk.orch.llm_router, "text", purpose="h635", on_token=seen.append) == "done"
    assert "".join(seen) == "done"

    model_rests.end()
    desk.sent.clear(), seen.clear()
    piece = json.dumps({"choices": [{"delta": {"content": "Half an ans"}}]})

    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield f"data: {piece}\n\n".encode()
            raise httpx.ReadError("synthetic drop")

    desk.answers["lm-studio"] = lambda row: httpx.Response(200, stream=Broken())
    with pytest.raises(auxiliary_text.AuxiliaryBackendFailure):
        await run_oneshot(desk.orch.llm_router, "text", purpose="h635", on_token=seen.append)
    assert "".join(seen).startswith("Half ") and "side-b" not in str(desk.wires()) and len(desk.sent) == 1


async def test_without_a_server_for_its_own_model_the_list_names_the_other_one(desk):
    await desk.save("review", local("side-b"))
    router = desk.orch.llm_router
    settings_db.put_category("llm", {"auxiliary_fallbacks": {"review": [local("tiny:1b", provider="ollama", origin=OLLAMA)]}})
    desk.answers["ollama"] = answers_as(tiny_1b_local="{}")
    router._backend = None
    assert await desk.orch._review_llm("PRIVATE") == "{}"
    settings_db.put_category("llm", {"auxiliary_fallbacks": {}})
    with pytest.raises(RuntimeError, match="No local LLM backend"):
        await desk.orch._review_llm("PRIVATE")


async def test_a_text_too_long_for_a_smaller_model_is_not_cut_to_fit(desk, monkeypatch):
    await desk.save("oneshot", local("side-b"), local("side-c"))
    monkeypatch.setattr(LMStudioBackend, "context_window", lambda self, model: 512 if model == "side-b" else 32_000,
                        raising=False)
    desk.answers["lm-studio"] = answers_as(side_b="cut", side_c="whole")
    assert await run_oneshot(desk.orch.llm_router, "word " * 2_000, purpose="h635") == "whole"
    assert [row.model for row in desk.sent] == ["side-a", "side-c"]


async def test_when_nothing_answers_the_task_ends_as_its_own_model_did(desk):
    await desk.save("session_title", claude_row(), local("side-b"))
    desk.answers["anthropic"] = 529
    await desk.begin()
    assert desk.title() == "What is two plus two?"        # the first words, as without a model
    last = (await desk.view("session_title"))["last"]
    assert last["model"] == "" and [row["model"] for row in last["tried"]] == ["side-a", HAIKU, "side-b"]


async def test_a_job_that_pins_its_model_never_reaches_a_side_list(desk):
    await desk.save("review", local("side-b"))
    with selection_scope({"model": "pinned", "provider": "ollama"}), pytest.raises(SelectionError):
        await generate_local_auxiliary(desk.orch.llm_router, "review", system="s", prompt="t", max_tokens=8, temperature=0)
    assert desk.sent == []


# ── who may change a list ─────────────────────────────────────────────────────────

async def test_a_list_changes_only_after_a_review_by_the_owner(desk):
    assert (await desk.http.get(URL, params={"task": "review"}, headers={"X-User-Token": "guest-value"})).status_code in (401, 403)
    assert (await desk.http.get(URL, params={"task": "nonsense"}, headers=OWNER)).status_code == 404
    old = await desk.view("review")
    await desk.save("review", local("side-b"))
    await desk.save("session_title", claude_row())
    stale = await desk.http.put(URL, params={"task": "review"}, headers=OWNER,
                                json={"revision": old["revision"], "rows": [], "acknowledge_context": True})
    assert stale.status_code == 409
    assert (await desk.put("session_title", gemini_row())).status_code == 422          # the cloud was not accepted
    assert (await desk.put("session_title", {**claude_row(), "host": "other.example"}, acknowledge_cloud=True)).status_code == 422
    # The general settings form cannot open a way out.
    generic = await desk.http.put("/api/admin/settings/llm", headers=OWNER, json={"auxiliary_fallbacks": {"compression": [claude_row()]}})
    assert generic.status_code != 200 or "auxiliary_fallbacks" in generic.text
    assert (await desk.view("compression"))["rows"] == []
    # Clearing one list leaves the other.
    await desk.save("review")
    assert (await desk.view("session_title"))["rows"] == [claude_row()]
    assert (await desk.view("session_title"))["sends"].startswith("The first message")


async def test_a_model_a_policy_names_for_a_task_is_not_replaced(desk, monkeypatch):
    await desk.save("review", local("side-b"))
    pins = {"auxiliary_models": {"review": "side-a"}}
    monkeypatch.setattr(managed_scope, "setting_pin", lambda cat, key, current=None:
                        (pins[key], "managed") if cat == "llm" and key in pins else None)
    desk.answers["lm-studio"] = answers_as(side_b="{}", side_c="{}")
    assert is_backend_failure_reply(await desk.orch._review_llm("text"))
    assert (await desk.view("review"))["blocked"] == "pinned_primary"
    # A policy that also names the list is followed, and the owner cannot edit it.
    pins["auxiliary_fallbacks"] = {"review": [local("side-c")]}
    assert await desk.orch._review_llm("text") == "{}" and desk.sent[-1].model == "side-c"
    assert (await desk.view("review"))["managed"] is True
    assert (await desk.put("review", local("side-b"))).status_code == 409


def cli(*args, answers=""):
    out, err = io.StringIO(), io.StringIO()
    code = main(["config", "fallbacks", *args], context=Context(environ={}, out=out, err=err, inp=io.StringIO(answers)))
    return code, out.getvalue(), err.getvalue()


async def test_the_terminal_edits_one_tasks_list_and_asks_for_the_same_consent(desk):
    from agents.core.llm.fallback_settings import read_auxiliary_fallbacks, read_local_fallbacks

    assert cli("--task", "session_title", "add", "lm-studio", "http://127.0.0.1:1234", "side-b")[0] == 0
    code, _, err = cli("--task", "session_title", "add", "anthropic", HAIKU)
    assert code != 0 and CLAUDE_HOST in err and "The first message of a new conversation" in err
    assert cli("--task", "session_title", "add", "anthropic", HAIKU, "--accept-cloud")[0] == 0
    code, _, err = cli("--task", "review", "add", "anthropic", HAIKU, "--accept-cloud")
    assert code != 0 and "stays on this machine" in err
    assert cli("--task", "nonsense", "list")[0] != 0
    assert read_auxiliary_fallbacks() == {"session_title": [local("side-b"), claude_row()]} and read_local_fallbacks() == []
    code, out, _ = cli("--task", "session_title", "list")
    assert code == 0 and f"2. anthropic {HAIKU} (cloud, {CLAUDE_HOST})" in out
    said = cli("--task", "session_title", "edit", answers="move 2 1\nsave\n")
    assert said[0] == 0, said
    assert read_auxiliary_fallbacks()["session_title"] == [claude_row(), local("side-b")]
    assert cli("--task", "session_title", "clear")[0] == 0 and read_auxiliary_fallbacks() == {}
    # The general command does not open a way round the consent.
    assert main(["config", "set", "llm.auxiliary_fallbacks", json.dumps({"compression": [claude_row()]})],
                context=Context(environ={}, out=io.StringIO(), err=io.StringIO())) != 0
    assert read_auxiliary_fallbacks() == {}


async def test_a_refused_request_lets_a_second_cloud_answer(desk):
    await desk.save("session_title", claude_row(), claude_row("claude-sonnet-4-5"))
    desk.answers["anthropic"] = answers_as(claude_sonnet_4_5="Adding small numbers")
    await desk.begin()
    assert desk.title() == "Adding small numbers"


async def test_a_row_that_repeats_the_tasks_own_model_is_not_asked_again(desk):
    await desk.save("oneshot", local("side-b"))
    settings_db.put_category("llm", {"auxiliary_models": {"oneshot": "side-b"}})
    for _ in range(2):                  # the second time it rests, and is asked once all the same
        desk.sent.clear()
        with pytest.raises(auxiliary_text.AuxiliaryBackendFailure):
            await run_oneshot(desk.orch.llm_router, "text", purpose="h635")
        assert desk.wires() == [("lm-studio", "side-b")]


async def test_a_provider_that_refused_the_key_gets_the_text_once(desk):
    await desk.save("session_title", claude_row(), claude_row("claude-sonnet-4-5"), local("side-b"))
    desk.answers = {"anthropic": 401, "lm-studio": answers_as(side_b="Adding small numbers")}
    await desk.begin()
    assert desk.title() == "Adding small numbers" and "claude-sonnet-4-5" not in {row.model for row in desk.sent}
    assert "refused the key" in (await desk.view("session_title"))["last"]["tried"][-1]["reason"]


async def test_a_tasks_own_time_limit_starts_no_rest(desk, monkeypatch):
    """The model may only be slow, and its rest would move the conversation to the next row too."""
    await desk.save("review", local("side-b"))

    async def silent(row):
        await asyncio.sleep(30)

    desk.answers["lm-studio"] = silent
    desk.sent.clear()
    monkeypatch.setattr(desk.orch, "_FACT_EXTRACTION_TIMEOUT_S", 0.5, raising=False)
    with pytest.raises(TimeoutError):
        await desk.orch._extract_facts("My sister moved to Bergen last spring", None, desk.orch._fact_extractor())
    assert desk.wires() == [("lm-studio", "side-a")] and model_rests.Rests().names() == []


async def test_a_model_that_sends_nothing_of_a_summary_rests(desk):
    await desk.save("compression", local("side-b"))

    async def silent(row):
        await asyncio.sleep(30)

    desk.answers["lm-studio"] = silent
    with pytest.raises(RuntimeError, match="sent nothing"):
        await generate_local_auxiliary(desk.orch.llm_router, "compression", system="s", prompt="text", max_tokens=8,
                                       temperature=0, summary_idle=0.3)
    assert [name[2] for name in model_rests.Rests().names()] == ["side-a"]
