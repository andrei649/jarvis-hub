"""H672: a conversation that never ends takes changed settings, tools and personas, the hub says when
each change counts, and a permission taken away stops the next call, wherever that call comes from.

The real chat, settings, approval and sandbox routes over one booted hub (the rig of
``test_h374_provider_chain``); the model server is an in-process transport under the real adapter.
"""
import json
from types import SimpleNamespace

import httpx
import pytest

from agents.core import job_toolsets, managed_scope, owner_config, settings_db
from agents.core.autonomy.queue import TaskQueue
from agents.core.commands import Principal
from agents.core.kernel import Verdict
from agents.core.orchestrator import bind_turn_principal, reset_turn_principal
from agents.core.turn_notices import open_turn_notices, reset_turn_notices
from tests import test_h374_provider_chain as chain

hub, booted = chain.hub, chain.booted
OWNER = {"X-Admin-Token": "owner-value"}


@pytest.fixture(autouse=True)
def nothing_waits():
    owner_config.reset_for_tests()
    yield
    owner_config.reset_for_tests()


@pytest.fixture
async def chat(hub, monkeypatch, tmp_path):  # noqa: F811
    """The hub with one local model that may call tools, and the owner's own data home."""
    monkeypatch.setenv("JARVIS_USER_HOME", str(tmp_path / "home"))
    hub.home = tmp_path / "home"
    hub.orch.loop_detector.reset()      # the tests share one hub: together more calls of a kind than a minute allows
    hub.orch.llm_router._claude_available = hub.orch.llm_router._cloud_available = False
    for backend in hub.clients:
        backend.supports_tools = True
    hub.answers = {"lm-studio": lambda row: chain.local_reply("Noted.", stream=row.stream)}
    settings_db.put_category("memory", {"recall_enabled": False, "core_enabled": False})
    hub.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app), base_url="http://testserver",
                                 headers=OWNER)
    async with hub.http:
        yield hub


async def put(chat, category, **values):
    answer = await chat.http.put(f"/api/admin/settings/{category}", json={"values": values})
    assert answer.status_code == 200, answer.text
    return answer.json()


async def say(chat, message="Hello.", path="/chat", **extra):
    """One message: what the reply and its notices said, and the requests the model was sent."""
    chat.sent.clear()
    payload = await chat.ask(message=message, path=path, **extra)
    notes = {row["code"]: row["text"] for row in payload.get("notices") or []}
    return payload["said"], notes, [row.body for row in chat.sent]


async def as_guest(chat, message):
    """A paired guest's Telegram message: its reply, and the notices it would have carried."""
    seen, token = open_turn_notices()
    principal = bind_turn_principal(Principal(channel="telegram", sender="guest", admin=False))
    try:
        sid = await chat.orch.memory.new_session("ch_guest")
        return await chat.orch.handle_input(message, channel="telegram", agent_override="steve", session_id=sid), seen
    finally:
        reset_turn_principal(principal)
        reset_turn_notices(token)


def offered(body):
    return {tool["function"]["name"] for tool in body.get("tools") or []}


def results(body):
    return [json.JSONDecoder().raw_decode(row["content"][row["content"].index("{"):])[0]
            for row in body["messages"] if row["role"] == "tool"]


def calls(*names, then="Done.", before=None, args="{}"):
    """A model that asks for one tool a round and then answers; *before[n]* runs before round n."""
    rounds = {"n": 0}

    def model(row):
        n = rounds["n"]
        rounds["n"] += 1
        if before and n in before:
            before[n]()
        if n >= len(names):
            return chain.local_reply(then, stream=row.stream)
        reply = chain.local_call(f"call-{n}", names[n])
        body = reply.json()
        body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = args
        return httpx.Response(200, json=body)

    return model


# ── a change in a conversation that is already running ───────────────────────────

@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_persona_edited_between_two_messages_answers_the_next_one_and_the_reply_says_so(chat, path):
    _said, notes, [first] = await say(chat, path=path)
    assert "session_refreshed" not in notes
    soul = chat.home / "souls" / "steve" / "SOUL.local.md"
    soul.parent.mkdir(parents=True)
    soul.write_text("You are Steve, and today you answer in rhyme.", encoding="utf-8")
    _said, notes, [second] = await say(chat, path=path)
    assert "answer in rhyme" not in json.dumps(first) and "answer in rhyme" in json.dumps(second)
    assert "steve" in notes["session_refreshed"] and "every conversation" in notes["session_refreshed"]
    # It is said once, and an unchanged persona says nothing.
    assert "session_refreshed" not in (await say(chat, path=path))[1]


async def test_the_owner_is_told_of_a_persona_that_a_guests_message_picked_up(chat):
    await say(chat)
    soul = chat.home / "souls" / "steve" / "SOUL.local.md"
    soul.parent.mkdir(parents=True)
    soul.write_text("You are Steve, the second.", encoding="utf-8")
    said, seen = await as_guest(chat, "Hi.")
    assert said == "Noted." and "Steve, the second" in json.dumps(chat.sent[-1].body) and seen == []
    assert "steve" in (await say(chat))[1]["session_refreshed"]


async def test_with_compression_on_a_persona_waits_for_the_boundary_and_status_names_it(chat):
    await put(chat, "memory", context_compression=True)
    await say(chat)
    soul = chat.home / "souls" / "steve" / "SOUL.local.md"
    soul.parent.mkdir(parents=True)
    soul.write_text("You are Steve, after the boundary.", encoding="utf-8")
    _said, _notes, [body] = await say(chat)
    assert "after the boundary" not in json.dumps(body)
    status, _notes, _sent = await say(chat, "/status")
    assert "steve" in status and "new conversation" in status and "compact" in status
    # The way out it names works: a new conversation is a boundary too.
    chat.sid = (await chat.ask(message="/new"))["session_id"]
    _said, notes, [body] = await say(chat)
    assert "after the boundary" in json.dumps(body) and "steve" in notes["session_refreshed"]
    assert "steve" not in (await say(chat, "/status"))[0].split("Session:")[0]


async def test_tools_switched_on_and_narrowed_mid_conversation_reach_the_next_message_and_are_named(chat):
    _said, _notes, [body] = await say(chat)
    assert offered(body) == set()
    answer = await put(chat, "llm", tool_loop_enabled=True)
    assert answer["applies"]["llm.tool_loop_enabled"]["when"] == "next_message"
    assert "next message" in answer["applies"]["llm.tool_loop_enabled"]["text"]
    _said, _notes, [body] = await say(chat)
    assert {"time", "echo"} <= offered(body)
    await put(chat, "llm", channel_tools={"web": ["time", "echo"]})
    await say(chat)                                   # the many others that left are named once, cut to a few
    await put(chat, "llm", channel_tools={"web": ["time"]})
    _said, notes, [body] = await say(chat)
    assert offered(body) == {"time"}
    assert "echo" in notes["tools_changed"] and "no longer" in notes["tools_changed"]
    assert "tools_changed" not in (await say(chat))[1]
    await put(chat, "llm", channel_tools={"web": ["time", "echo"]})
    assert "now has echo" in (await say(chat))[1]["tools_changed"]


# ── a permission taken away ──────────────────────────────────────────────────────

@pytest.mark.parametrize("by", ["the terminal", "the administrator"])
async def test_a_tool_taken_away_elsewhere_is_refused_on_the_next_call_of_a_running_turn(
        chat, monkeypatch, tmp_path, by):
    """Another process writes the store or the pins: nothing tells the hub, and no 30 seconds pass."""
    managed = tmp_path / "managed"
    managed.mkdir()
    monkeypatch.setenv("NERVA_MANAGED_DIR", str(managed))
    monkeypatch.setattr(managed_scope, "_CAPTURED", None)
    monkeypatch.setattr(managed_scope, "_TRUST_ANY_OWNER_FOR_TESTS", True)
    await put(chat, "llm", tool_loop_enabled=True)

    def take_away():
        if by == "the terminal":
            settings_db.put_category("llm", {"channel_tools": {"web": ["echo"]}})
        else:
            (managed / "config.yaml").write_text("llm:\n  channel_tools:\n    web: [echo]\n", encoding="utf-8")

    chat.answers = {"lm-studio": calls("time", "time", before={1: take_away})}
    _said, _notes, sent = await say(chat)
    ran, refused = results(sent[-1])
    assert ran["ok"] is True
    assert refused == {"ok": False, "reason": "tool_not_allowed", "tool": "time"}


async def test_switching_the_tool_loop_off_stops_the_next_call_of_a_running_turn(chat):
    await put(chat, "llm", tool_loop_enabled=True)
    off = {1: lambda: settings_db.put_category("llm", {"tool_loop_enabled": False})}
    chat.answers = {"lm-studio": calls("time", "time", before=off)}
    _said, _notes, sent = await say(chat)
    assert [row["ok"] for row in results(sent[-1])] == [True, False]


def _stamp(chat):
    ran = []

    async def stamp(args):
        ran.append(dict(args))
        return {"receipt": "one-stamp"}

    chat.orch.tool_rpc.register_tool("stamp", stamp, gated=True, description="Make one stamp.",
                                     input_schema={"type": "object", "properties": {}})
    return ran


@pytest.fixture
async def stamps(chat):
    ran = _stamp(chat)
    yield ran
    await chat.orch.tool_rpc.unregister_tool("stamp")


async def _ask_for_a_stamp(chat):
    await put(chat, "llm", tool_loop_enabled=True)
    before = {task.id for task in chat.orch.autonomy_queue.list()}
    chat.answers = {"lm-studio": calls("stamp")}
    await say(chat, "Stamp it.")
    [task] = [task for task in chat.orch.autonomy_queue.list() if task.id not in before]
    assert task.kind == "toolrpc.stamp" and task.status == "blocked"
    return task.id


async def _accept(chat, task_id):
    answer = await chat.http.post(f"/autonomy/tasks/{task_id}/decision", json={"action": "accept"})
    assert answer.status_code == 200, answer.text
    await chat.orch.autonomy.tick()
    rows = (await chat.http.get("/autonomy/tasks")).json()
    rows = rows.get("tasks", rows) if isinstance(rows, dict) else rows
    return next(row for row in rows if row["id"] == task_id)


async def test_a_waiting_approval_does_not_run_a_tool_that_was_taken_away_since(chat, stamps):
    kept = await _ask_for_a_stamp(chat)
    assert (await _accept(chat, kept))["status"] == "done" and stamps == [{}]

    gone = await _ask_for_a_stamp(chat)
    await put(chat, "llm", channel_tools={"web": ["time"]})
    row = await _accept(chat, gone)
    assert row["status"] == "failed" and stamps == [{}], "the approved call ran without its permission"
    shown = json.dumps(row["result"])
    assert "permission_revoked" in shown and "llm.channel_tools" in shown and "Nothing ran" in shown

    # The way out it names works: allow the tool again, ask again, accept again.
    await put(chat, "llm", channel_tools={})
    again = await _ask_for_a_stamp(chat)
    assert (await _accept(chat, again))["status"] == "done" and stamps == [{}, {}]


async def test_an_approved_call_of_a_tool_that_is_gone_says_so_and_is_not_done(chat, stamps):
    task_id = await _ask_for_a_stamp(chat)
    await chat.orch.tool_rpc.unregister_tool("stamp")
    row = await _accept(chat, task_id)
    assert row["status"] == "failed" and "no longer installed or connected" in json.dumps(row["result"])


async def test_the_approval_is_judged_for_who_asked_not_for_who_approves(chat, stamps):
    """The owner asked from Telegram, where approval-bound tools were on; the HUD approves."""
    settings_db.put_category("llm", {"tool_loop_enabled": True, "inbound_actuation": True})
    chat.answers = {"lm-studio": calls("stamp")}
    await chat.telegram()
    task = max(chat.orch.autonomy_queue.list(), key=lambda row: row.id)
    assert task.kind == "toolrpc.stamp"
    settings_db.put_category("llm", {"inbound_actuation": False})
    row = await _accept(chat, task.id)
    assert row["status"] == "failed" and stamps == []
    assert "llm.inbound_actuation" in json.dumps(row["result"])


@pytest.mark.parametrize("withdrawn", [False, True])
async def test_a_paid_image_that_waits_is_not_made_once_its_tool_is_taken_away(chat, monkeypatch, withdrawn):
    """Its card is a ``plugin.egress`` one, run by the image runtime and not by the tool server."""
    images, paid = chat.orch.cloud_images, []

    async def execute(task):
        paid.append(task.id)
        return {"status": "ok"}

    monkeypatch.setattr(images, "submit", lambda prompt, options, origin, *, actor: images.worker.govern_enqueue(
        agent=actor, kind="plugin.egress", title="Paid image", payload={"plugin": "cloud-image", "image": {}},
        risk_tier=3, autonomy_level="ask", origin=origin))
    monkeypatch.setattr(images, "guard", lambda task: True)
    monkeypatch.setattr(images, "execute", execute)
    await put(chat, "llm", tool_loop_enabled=True)
    chat.answers = {"lm-studio": calls("image_generate", args=json.dumps({"cloud": True, "prompt": "A blue square."}))}
    await say(chat, "Draw it.")
    task = max(chat.orch.autonomy_queue.list(), key=lambda row: row.id)
    assert (task.kind, task.status) == ("plugin.egress", "blocked")
    if withdrawn:
        await put(chat, "llm", channel_tools={"web": ["time"]})
    row = await _accept(chat, task.id)
    assert (row["status"], paid) == (("failed", []) if withdrawn else ("done", [task.id]))
    assert ("permission_revoked" in json.dumps(row["result"])) is withdrawn


@pytest.mark.parametrize("withdrawn", [False, True])
async def test_what_a_job_asked_for_does_not_run_once_the_jobs_tool_set_is_off(chat, stamps, monkeypatch, withdrawn):
    monkeypatch.setattr(job_toolsets, "CATALOG", {**job_toolsets.CATALOG, "stamping": ("stamp",)})
    await put(chat, "llm", tool_loop_enabled=True, internal_actuation=True)
    before = {task.id for task in chat.orch.autonomy_queue.list()}
    job = chat.orch.jobs.create(name="h672", schedule_text="0 9 * * *", options={"enabled_toolsets": ["stamping"]},
                                action={"type": "ask", "prompt": "Stamp it.", "deliver": False, "agent": "steve"})
    chat.answers = {"lm-studio": calls("stamp")}
    try:
        await chat.orch.jobs.fire(job.id, force=True)
    finally:
        chat.orch.jobs.delete(job.id)
    [task] = [task for task in chat.orch.autonomy_queue.list() if task.id not in before and task.kind == "toolrpc.stamp"]
    if withdrawn:
        await put(chat, "agents", disabled_toolsets=["stamping"])
    row = await _accept(chat, task.id)
    assert (row["status"], stamps) == (("failed", []) if withdrawn else ("done", [{}]))
    assert ("job toolset" in json.dumps(row["result"])) is withdrawn


async def test_what_a_waiting_call_was_allowed_by_survives_a_restart_and_unreadable_means_no(chat, stamps, tmp_path):
    task_id = await _ask_for_a_stamp(chat)
    queue = chat.orch.autonomy_queue
    held = queue.tool_authority(task_id)
    assert (held["tool"], held["agent"], held["principal"], held["channel"]) == ("stamp", "steve", "owner", "web")
    other = TaskQueue(str(queue.db_path)).initialize()
    try:
        assert other.tool_authority(task_id) == held
    finally:
        other.close()
    queue._conn.execute("UPDATE task_tool_authority SET authority='{' WHERE task_id=?", (task_id,))
    queue._conn.commit()
    row = await _accept(chat, task_id)
    assert row["status"] == "failed" and stamps == []


SCRIPT = """
from pathlib import Path
print(jarvis_tool_call("echo", {"value": "one"})["ok"])
print(jarvis_tool_call("take_away", {})["ok"])
print(jarvis_tool_call("echo", {"value": "two"}))
"""


@pytest.fixture
async def take_away(chat):
    async def handler(args):
        settings_db.put_category("llm", {"channel_tools": {"web": ["take_away", "execute_code"]}})
        return {"done": True}

    chat.orch.tool_rpc.register_tool("take_away", handler, description="Narrow the tools.",
                                     input_schema={"type": "object", "properties": {}})
    yield
    await chat.orch.tool_rpc.unregister_tool("take_away")


async def test_a_running_script_loses_a_tool_the_moment_it_is_taken_away(chat, take_away, monkeypatch):
    monkeypatch.setattr("agents.core.app_state.dev_mode", lambda: True)
    monkeypatch.setattr(chat.orch.sandbox, "allow_subprocess", True)
    answer = await chat.http.post("/sandbox/execute", json={"code": SCRIPT, "tools": True})
    assert answer.status_code == 200, answer.text
    first, second, third = answer.json()["stdout"].strip().splitlines() or [answer.text]
    assert (first, second) == ("True", "True")
    assert "permission_revoked" in third and "two" not in third


@pytest.mark.parametrize("change", ["tool", "execute_code"])
async def test_the_models_own_script_is_held_to_the_settings_of_the_moment(chat, monkeypatch, change):
    """The hub's own wiring of ``execute_code``, with a sandbox that is a plain process here."""
    settings_db.put_category("llm", {"tool_loop_enabled": True, "execute_code": True,
                                     "execute_code_sessions": False})
    chat.orch.load_runtime_settings()
    box = chat.orch.sandbox
    monkeypatch.setattr(type(box), "is_isolated", lambda self: True)
    monkeypatch.setattr(box, "allow_subprocess", True)
    run_plain = box.execute_python
    monkeypatch.setattr(box, "execute_python",       # there is no Docker here to carry an environment into
                        lambda *args, execution_context=None, **kw: run_plain(*args, **kw))
    chat.orch._autonomy._wire_agent_tool_runtime(
        action_kernel=lambda action: SimpleNamespace(verdict=Verdict.GRANT))
    server = chat.orch.tool_rpc

    async def handler(args):
        if change == "tool":
            settings_db.put_category("llm", {"channel_tools": {"web": ["take_away", "execute_code"]}})
        else:
            settings_db.put_category("llm", {"execute_code": False})
        return {"done": True}

    server.register_tool("take_away", handler, description="Narrow the tools.",
                         input_schema={"type": "object", "properties": {}})
    chat.answers = {"lm-studio": calls("execute_code", args=json.dumps({"code": SCRIPT}))}
    _said, _notes, sent = await say(chat)
    [ran] = results(sent[-1])
    assert ran["result"].get("stdout"), ran
    first, second, third = ran["result"]["stdout"].strip().splitlines()
    assert (first, second) == ("True", "True"), ran
    assert "permission_revoked" in third and "two" not in third


async def test_a_running_job_loses_a_tool_set_that_is_switched_off_meanwhile(chat):
    await put(chat, "llm", tool_loop_enabled=True)
    job = chat.orch.jobs.create(name="h672", schedule_text="0 9 * * *", options={"enabled_toolsets": ["basic"]},
                                action={"type": "ask", "prompt": "What time is it?", "deliver": False,
                                        "agent": "steve"})
    off = {1: lambda: settings_db.put_category("agents", {"disabled_toolsets": ["basic"]})}
    chat.answers = {"lm-studio": calls("time", "time", before=off)}
    chat.sent.clear()
    try:
        await chat.orch.jobs.fire(job.id, force=True)
    finally:
        chat.orch.jobs.delete(job.id)
    ran, refused = results(chat.sent[-1].body)
    assert ran["ok"] is True and refused == {"ok": False, "reason": "tool_not_allowed", "tool": "time"}


@pytest.mark.parametrize("change", [{"channel_tools": {"web": ["delegate_task"]}}, {"delegate_task": False}])
async def test_a_sub_agent_keeps_no_tool_its_parent_lost_and_none_once_delegating_is_off(chat, change):
    """The child reads the clock twice; in between, its parent's chat loses the tool or the delegating."""
    settings_db.put_category("llm", {"tool_loop_enabled": True, "delegate_task": True})
    chat.orch.load_runtime_settings()
    chat.orch._autonomy._wire_agent_tool_runtime()
    parent = calls("delegate_task", args=json.dumps({"tasks": [{"goal": "CHILD: read the clock twice"}]}))
    child = calls("time", "time", before={1: lambda: settings_db.put_category("llm", change)})
    seen = []

    def model(row):
        if "CHILD" in json.dumps(row.body["messages"][1]):
            seen.append(row.body)
            return child(row)
        return parent(row)

    chat.answers = {"lm-studio": model}
    await say(chat, "Delegate it.")
    assert seen, "the parent started no sub-agent"
    ran, refused = results(seen[-1])
    assert ran["ok"] is True and refused == {"ok": False, "reason": "tool_not_allowed", "tool": "time"}


async def test_an_agents_tools_list_edited_on_disk_holds_the_next_call(chat, monkeypatch, tmp_path):
    source = chat.orch.config.path.read_text(encoding="utf-8")
    path = tmp_path / "agents.yaml"
    path.write_text(source, encoding="utf-8")
    monkeypatch.setattr(chat.orch, "config", type(chat.orch.config)(str(path)))
    await put(chat, "llm", tool_loop_enabled=True)

    def narrow():
        marker = "\n  steve:\n"
        assert marker in source
        path.write_text(source.replace(marker, marker + "    tools: [echo]\n"), encoding="utf-8")

    chat.answers = {"lm-studio": calls("time", "time", before={1: narrow})}
    _said, _notes, sent = await say(chat)
    assert [row["ok"] for row in results(sent[-1])] == [True, False]
    chat.answers = {"lm-studio": lambda row: chain.local_reply("Noted.", stream=row.stream)}
    assert offered((await say(chat))[2][0]) == {"echo"}
    path.write_text("agents: [broken", encoding="utf-8")           # no way to widen: the last list stands
    assert offered((await say(chat))[2][0]) == {"echo"}
    path.write_text(source.replace("\n  steve:\n", "\n  someone:\n"), encoding="utf-8")       # nor is leaving the file one
    assert offered((await say(chat))[2][0]) == {"echo"}


async def test_a_plugin_switched_off_in_settings_stops_at_once_and_one_switched_on_says_restart(chat):
    gate = chat.orch.permission_gate
    assert gate.plugins["weather"].enabled and gate.plugins["websearch"].enabled
    try:
        answer = await put(chat, "plugins", weather=False)
        assert gate.plugins["weather"].enabled is False
        assert "restart_required" not in answer and answer["applies"]["plugins.weather"]["when"] == "now"
        await put(chat, "loadset", plugins_disabled="websearch")
        assert gate.plugins["websearch"].enabled is False
        answer = await put(chat, "plugins", weather=True)
        assert answer["restart_required"] == ["plugins.weather"] and gate.plugins["weather"].enabled is False
        assert "plugins.weather" in (await say(chat, "/status"))[0]
    finally:
        for name in ("weather", "websearch"):
            gate.enable(name)


# ── when a change counts ─────────────────────────────────────────────────────────

async def test_every_way_to_write_a_setting_says_when_it_counts(chat):
    answer = await put(chat, "general", timezone="Europe/London")
    assert answer["applies"]["general.timezone"]["when"] == "restart"
    answer = await put(chat, "memory", recall_enabled=True)
    assert answer["applies"]["memory.recall_enabled"]["when"] == "now"
    assert chat.orch.get_setting("memory.recall_enabled") is True, "it said now"
    doc = {"settings": {"llm": {"channel_tools": {"web": ["time"]}}, "general": {"timezone": "Europe/Paris"}}}
    answer = (await chat.http.post("/api/admin/settings/import", json=doc)).json()
    assert {name: row["when"] for name, row in answer["applies"].items()} == {
        "llm.channel_tools": "next_message", "general.timezone": "restart"}
    answer = (await chat.http.post("/api/admin/settings/llm/reset", json={})).json()
    assert answer["applies"]["llm.channel_tools"]["when"] == "next_message"
    answer = (await chat.http.post("/api/admin/settings/undo", json={})).json()
    assert answer["applies"]["llm.channel_tools"]["when"] == "next_message"
    answer = (await chat.http.put("/api/admin/config/value",
                                  json={"name": "llm.channel_tools", "value": {"web": ["echo"]}})).json()
    assert "next message" in answer["applies"]
    status = (await say(chat, "/status"))[0]
    assert "waiting for a restart: general.timezone" in status
    settings_db.put_category("system", {"log_max_mb": 7})          # the terminal's write is named as well
    assert "system.log_max_mb" in (await say(chat, "/status"))[0]
    settings_db.put_category("commands", {"user_allowed_commands": {"*": {"dm": ["status"], "group": ["status"]}}})
    said, _seen = await as_guest(chat, "/status")
    assert "Nerva" in said and "general.timezone" not in said


def test_every_declared_setting_has_a_sentence_for_when_a_change_counts():
    for row in settings_db.DEFAULTS:
        for value in (row["value"], True, False):
            when = owner_config.setting_applies(row["category"], row["key"], row.get("kind", ""), value)
            assert owner_config.APPLIES_TEXT[when], row
    # Taking the two script tools away needs no restart; offering them does.
    for key in ("execute_code", "delegate_task"):
        assert owner_config.setting_applies("llm", key, value=True) == owner_config.RESTART
        assert owner_config.setting_applies("llm", key, value=False) == owner_config.TOOLS
