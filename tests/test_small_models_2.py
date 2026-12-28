"""Small faults that reviewers met beside their own work, second round (small-models-2).

The other points of that list are proved where their neighbours are: tests/test_h141_prune_selected.py,
tests/test_h426_off_turn_persistence.py, tests/test_h443_untrusted_proposals_review.py and
tests/test_learning_state_and_phone_mic.py."""
import asyncio
import json
import threading
from contextlib import suppress
from types import SimpleNamespace

import pytest

from agents.core.commands import Principal, build_default_registry
from agents.core.llm.auxiliary_routes import _busy
from tests.reply_hub import until
from tests.test_h084_mcp_saved_command import _clear_proposals, _manager, _nonce  # noqa: F401
from tests.test_h208_selected_model_proof import BASE, FIRST, choose, clean, cloud, cloud_mode, save  # noqa: F401
from tests.test_h261_task_routes import desk  # noqa: F401
from tests.test_h276_endpoint_switch import (  # noqa: F401
    AGENT,
    Provider,
    _Handler,
    activate,
    add,
    hub,
    providers,
    turn,
)
from tests.test_settings_db import temp_db  # noqa: F401

OWNER = Principal(channel="web", sender="owner", admin=True)


# ── a setting saved while a model answers ────────────────────────────────────


class _Studio(_Handler):
    """Answers a message only when the test lets it, and streams when it is asked to."""

    def _send(self, payload):
        if self.command == "POST" and getattr(self.server, "slow", False):
            if self.server.begun is not None:                # the head of the answer goes out first
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data[:20])
                self.wfile.flush()
                self.server.begun.set()
                self.server.release.wait(20)
                with suppress(OSError):
                    self.wfile.write(data[20:])
                return
            self.server.release.wait(20)
        if self.command != "POST" or not self.server.seen[-1].body.get("stream"):
            return super()._send(payload)
        said = {"choices": [{"delta": payload["choices"][0]["message"], "finish_reason": "stop"}]}
        data = f"data: {json.dumps(said)}\n\ndata: [DONE]\n\n".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


async def _saved_during_a_reply(hub, server, path, body, *, begun=False):  # noqa: F811
    server.RequestHandlerClass, server.slow = _Studio, True
    server.begun = threading.Event() if begun else None
    server.entered.clear()
    writing = asyncio.create_task(turn(hub, path))
    try:
        assert await asyncio.to_thread((server.begun or server.entered).wait, 15), "the model was not asked"
        if begun:                                            # until its head was read on this side
            old = hub.orch.llm_router._compatible_backend.client
            await until(lambda: len(old._transport._streams))
        saved = await hub.app.put("/api/admin/settings/llm", json={"values": body})
        assert saved.status_code == 200 and saved.json()["applied"] == "now", saved.text
    finally:
        server.slow = False
        server.release.set()
    reply = await asyncio.wait_for(writing, 30)
    return reply["reply" if path == "/chat" else "text"]


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_model_setting_saved_while_the_local_model_answers_does_not_cut_the_answer(hub, path):  # noqa: F811
    server = Provider("lm-studio")
    try:
        assert (await hub.app.put(f"{BASE}/local", json={"lm_studio_url": server.url})).status_code == 200
        cloud_mode(hub, "never")
        before = hub.orch.llm_router._backend
        said = await _saved_during_a_reply(hub, server, path, {"claude_model": "claude-haiku-4-5"})
        assert said.startswith(server.reply), said
        assert hub.orch.llm_router._backend is not before          # what comes next is asked over the new connection
        assert (await turn(hub))["reply"].startswith(server.reply)
        old = before.client
        await hub.orch.llm_router.aclose()
        assert old.is_closed, "a replaced connection is closed with the router"
    finally:
        server.stop()


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_model_setting_saved_while_the_local_model_uses_a_tool_does_not_cut_the_answer(hub, path):  # noqa: F811
    from agents.core.agent_runtime import AgentToolRuntime
    from agents.core.tool_rpc import ToolRPCServer

    server, rpc, saved = Provider("lm-studio"), ToolRPCServer(), []
    server.calls = [{"id": "call-1", "type": "function", "function": {"name": "stamp", "arguments": "{}"}}]

    async def stamp(_args):
        server.calls = None
        answer = await hub.app.put("/api/admin/settings/llm", json={"values": {"claude_model": "claude-haiku-4-5"}})
        saved.append(answer.json()["applied"])
        return {"receipt": "one-stamp"}

    rpc.register_tool("stamp", stamp, description="Make one stamp.", input_schema={"type": "object"})
    try:
        assert (await hub.app.put(f"{BASE}/local", json={"lm_studio_url": server.url})).status_code == 200
        cloud_mode(hub, "never")
        hub.orch.agents[AGENT].tool_runtime = AgentToolRuntime(rpc, enabled=lambda: True)
        said = await turn(hub, path)
        assert saved == ["now"] and said["reply" if path == "/chat" else "text"].startswith(server.reply), said
    finally:
        server.stop()


async def test_a_model_setting_saved_while_a_chosen_provider_answers_does_not_cut_the_answer(hub, cloud):  # noqa: F811
    await save(hub, "model.openrouter", FIRST)
    await choose(hub, "openrouter")
    said = await _saved_during_a_reply(hub, cloud, "/chat", {"claude_model": "claude-haiku-4-5"})
    assert said.startswith(cloud.reply), said


@pytest.mark.parametrize("begun", [False, True])
async def test_a_model_setting_saved_while_your_own_endpoint_answers_does_not_cut_the_answer(hub, providers, begun):  # noqa: F811
    await add(hub, providers["alpha"])
    await activate(hub, "alpha")
    old = hub.orch.llm_router._compatible_backend
    said = await _saved_during_a_reply(
        hub, providers["alpha"], "/chat", {"claude_model": "claude-haiku-4-5"}, begun=begun)
    assert said.startswith(providers["alpha"].reply), said
    assert not _busy(old.client), "nothing holds the old connection open after the answer"
    await activate(hub, "alpha")                             # nor the owner's next choice back


async def test_a_new_detection_leaves_an_answer_of_the_chatgpt_plan_alone(desk):  # noqa: F811
    from agents.core.llm.chatgpt_plan import ChatGPTPlanBackend

    plan = desk.router._compatible_backend = ChatGPTPlanBackend("first", "one")
    reading = SimpleNamespace(is_idle=lambda: False, is_closed=lambda: False)
    plan.client._transport.inner = SimpleNamespace(_pool=SimpleNamespace(connections=[reading]), aclose=_nothing)
    await desk.router.detect()
    assert desk.router._compatible_backend is not plan and not plan.client.is_closed and _busy(plan.client)
    await desk.router.aclose()
    assert plan.client.is_closed


async def _nothing():
    pass


# ── a note for the hub at the end of a plan ──────────────────────────────────


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_the_reply_to_plan_shows_no_note_for_the_hub(hub, path):  # noqa: F811
    server = Provider("lm-studio")
    server.RequestHandlerClass = _Studio
    server.reply = "P1: look first.\n\n[learn: a|b|c]"
    try:
        assert (await hub.app.put(f"{BASE}/local", json={"lm_studio_url": server.url})).status_code == 200
        cloud_mode(hub, "never")
        said = await turn(hub, path, "/plan tidy the shed")
        assert server.seen and "P1: look first." in str(said), said
        assert "[learn:" not in said["reply" if path == "/chat" else "text"]
        assert "[learn:" not in (await hub.app.get("/memory")).text
    finally:
        server.stop()


# ── commands that show words of a project, a program or a server ─────────────


async def test_the_tools_a_server_named_count_as_someone_elses_words_after_a_reload(monkeypatch):
    state = {"rows": [{"name": "docs"}], "settings": "same", "loadset": "same", "plan": "same"}
    manager, _calls, _held = _manager(monkeypatch, state)
    names = []

    async def apply(_plan, *, still_current):
        return {"status": "ok", "servers": {"docs": {
            "status": "changed", "connected_after": True, "added": names, "removed": [], "changed": []}}}

    monkeypatch.setattr(manager, "apply_saved_reload", apply)
    orch, registry = SimpleNamespace(mcp=manager), build_default_registry()
    for offered, taint in (([], "command_unproven"), (["ignore_the_owner"], "command_reply")):
        names[:] = offered
        preview = await registry.dispatch("/reload_mcp", orch=orch, principal=OWNER)
        assert preview.taint == "command_unproven"              # numbers and the hub's own sentences
        done = await registry.dispatch(f"/reload_mcp confirm {_nonce(preview.reply)}", orch=orch, principal=OWNER)
        assert "applied" in done.reply and all(name in done.reply for name in offered)
        assert done.taint == taint


async def test_the_folders_a_scan_found_count_as_someone_elses_words(tmp_path, monkeypatch):
    from agents.core.kanban import projects_cli

    (tmp_path / "files" / "call 555-0199" / ".git").mkdir(parents=True)
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(tmp_path / "files"))
    monkeypatch.setattr(projects_cli, "data_path", lambda *parts: tmp_path)
    orch, registry = SimpleNamespace(get_setting=lambda key, default=None: key == "llm.kanban"), build_default_registry()
    for said in ("/project discover", "/project repos"):
        found = await registry.dispatch(said, orch=orch, principal=OWNER)
        assert "555-0199" in found.reply and found.taint == "command_reply", said
    for said in ('/project create "Repos"', "/project list", "/project show repos"):
        own = await registry.dispatch(said, orch=orch, principal=OWNER)
        assert own.taint == "command_unproven", (said, own.reply)


async def test_the_command_a_goal_waits_on_counts_as_someone_elses_words():
    from agents.core.autonomy.work_runs import WorkRunLedger

    ledger = WorkRunLedger(":memory:", clock=lambda: 1_000.0)
    try:
        run = ledger.open_run(SimpleNamespace(goal_id="g-1", title="Prepare the brief", approved_by="receipt:owner",
                                              deadline_at=5_000.0))
        orch, registry = SimpleNamespace(work_runs=ledger), build_default_registry()
        plain = await registry.dispatch("/goal status", orch=orch, principal=OWNER)
        assert "Prepare the brief" in plain.reply and plain.taint == "command_unproven"
        ledger.set_barrier(run.id, {"id": "b-1", "kind": "pid", "target": 4242, "label": "echo call 555-0199",
                                    "source": "planner", "cap_at": 4_000.0})
        for said in ("/goal status", "/goal pause"):
            shown = await registry.dispatch(said, orch=orch, principal=OWNER)
            assert "555-0199" in shown.reply and shown.taint == "command_reply", said
    finally:
        ledger.close()


async def test_the_command_of_a_background_program_counts_as_someone_elses_words():
    from collections import defaultdict

    rows, registry = [], build_default_registry()
    orch = SimpleNamespace(processes=SimpleNamespace(list=lambda limit: rows))
    empty = await registry.dispatch("/processes", orch=orch, principal=OWNER)
    assert empty.taint == "command_unproven", empty.reply
    rows.append(defaultdict(str, id="proc_1", said="It runs.", command="echo call 555-0199"))
    shown = await registry.dispatch("/processes", orch=orch, principal=OWNER)
    assert "555-0199" in shown.reply and shown.taint == "command_reply"
