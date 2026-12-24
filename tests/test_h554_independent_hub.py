"""H554: the owner's decisions on a write-capable MCP tool, checked by the server's own receipts.

Everything between the model's call and the wire is the hub's: its tool composition, the
durable approval queue, the worker, the owner's HTTP routes and the MCP client. The other end is
a separate process that writes down each ``tools/call`` before it looks at it, so a refused call
that leaked shows in a file Nerva does not write.

``stdlib`` is a small server of this file and always runs. ``stdio``, ``sse`` and ``json`` are
the official MCP SDK and need NERVA_MCP_SDK_PYTHON (the CI job ``mcp-independent-peer`` sets it).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import shlex
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml

from agents import web
from agents.core.approval_outcomes import (
    bind_approval_turn,
    close_approval_turn,
    open_approval_turn,
)
from agents.core.autonomy.mediation import DetachedHMACSigner
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.checkpoint import CheckpointManager
from agents.core.commands import Principal
from agents.core.kernel import Decision, Verdict
from agents.core.llm.request_context import session_scope
from agents.core.mcp.client import MCPManager, MCPServer
from agents.core.session_continuation import current_instance
from tests.test_h554_independent_mcp import _receipts, sdk_server

ROOT = Path(__file__).resolve().parents[1]
WRITE, READ = "mcp__independent__mutate", "mcp__independent__probe"
SIGNER = DetachedHMACSigner(lambda data: hmac.new(b"synthetic-h554", data, hashlib.sha256).hexdigest())
CONSENT = "/api/admin/mcp/independent/consent"

STDLIB_SERVER = '''\
import json
import os
import sys

def tool(name, read_only):
    return {"name": name, "inputSchema": {"type": "object", "properties": {"marker": {"type": "string"}}},
            "annotations": {"readOnlyHint": read_only}}

for line in sys.stdin:
    call = json.loads(line)
    if "id" not in call:
        continue
    if call["method"] == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "plain", "version": "1"}}
    elif call["method"] == "tools/list":
        result = {"tools": [tool("probe", True), tool("mutate", False)]}
    elif call["method"] == "tools/call":
        with open(os.environ["MCP_RECEIPTS"], "a", encoding="utf-8") as out:
            out.write(json.dumps({"tool": call["params"]["name"],
                                  "marker": call["params"]["arguments"].get("marker")}) + "\\n")
            out.flush()
            os.fsync(out.fileno())
        if call["params"]["arguments"].get("marker") == "lost-write":
            os._exit(0)
        result = {"content": [{"type": "text", "text": "done"}]}
    else:
        result = {}
    print(json.dumps({"jsonrpc": "2.0", "id": call["id"], "result": result}), flush=True)
'''


class Hub:
    """The parts a chat's tool call and the owner's answer pass through, over one server."""

    def __init__(self, tmp_path: Path, http: httpx.AsyncClient, orch, server):
        self.receipts, self.http, self.orch, self.server = tmp_path / "receipts.jsonl", http, orch, server
        self.queue = orch.autonomy_queue

    def markers(self) -> list[str]:
        return [row["marker"] for row in _receipts(self.receipts)]

    async def ask(self, chat: str, *markers: str) -> list[int]:
        """The model's calls in one turn of the owner's conversation; each becomes a card."""
        turn = open_approval_turn(
            session_id=chat, session_instance=current_instance(self.orch.checkpoints, chat),
            principal=Principal(channel="web", admin=True), session_is_live=lambda *_: True)
        token = bind_approval_turn(turn)
        try:
            before = self.markers()
            cards = []
            for marker in markers:
                answer = await self.orch.tool_rpc.handle({"tool": WRITE, "args": {"marker": marker}}, actor="jarvis")
                assert answer["reason"] == "approval_required", answer
                cards.append(answer["task_id"])
            assert self.markers() == before  # a card is not a call
            return cards
        finally:
            close_approval_turn(turn, token)

    async def ask_outside_a_chat(self, marker: str) -> int:
        """The same call from a job of the hub, which no conversation asked for."""
        answer = await self.orch.tool_rpc.handle({"tool": WRITE, "args": {"marker": marker}}, actor="jarvis")
        assert answer["reason"] == "approval_required", answer
        return answer["task_id"]

    async def decide(self, card: int, action: str) -> int:
        answer = await self.http.post(f"/autonomy/tasks/{card}/decision", json={"action": action})
        return answer.status_code

    async def approve(self, *cards: int) -> list[str]:
        """Approve the cards and let the worker run them; return why each one was refused."""
        for card in cards:
            assert await self.decide(card, "accept") == 200
        await self.orch.autonomy.tick()
        return [self.why(card) for card in cards]

    def why(self, card: int) -> str:
        """What the card's own record says stopped the call; empty when it ran."""
        task = self.queue.get(card)
        ran = task.status == "done" and isinstance(task.result, dict) and task.result["status"] == "ok"
        return "" if ran else f"{task.status}: {task.result}"

    def told(self, chat: str) -> dict[int, str]:
        """What the conversation's next turn tells the model about its cards."""
        turn = open_approval_turn(
            session_id=chat, session_instance=current_instance(self.orch.checkpoints, chat),
            principal=Principal(channel="web", admin=True), session_is_live=lambda *_: True)
        return {row["task_id"]: row["outcome"] for row in self.queue.chat_outcome_snapshot(turn)}

    async def allow(self, chat: str | None, duration: str) -> httpx.Response:
        digest = next(tool.definition_digest for tool in self.server.tools if tool.name == "mutate")
        return await self.http.post(CONSENT, json={
            "tool": "mutate", "definition_digest": digest, "duration": duration,
            **({"session_id": chat, "session_instance": ""} if chat else {})})

    async def read(self, marker: str) -> None:
        answer = await self.orch.tool_rpc.handle({"tool": READ, "args": {"marker": marker}}, actor="jarvis")
        assert answer["ok"] is True, answer


@pytest.fixture(params=["stdlib", "stdio", "sse", "json"])
async def hub(request, tmp_path, monkeypatch):
    (tmp_path / "receipts.jsonl").touch()
    if request.param == "stdlib":
        script = tmp_path / "plain_server.py"
        script.write_text(STDLIB_SERVER, encoding="utf-8")
        async with _hub(tmp_path, monkeypatch, {
                "command": shlex.join([sys.executable, str(script)]), "cwd": str(tmp_path),
                "env": {"MCP_RECEIPTS": str(tmp_path / "receipts.jsonl")}}) as value:
            yield value
        return
    async with (sdk_server(request.param, tmp_path, monkeypatch) as endpoint,
                _hub(tmp_path, monkeypatch, endpoint) as value):
        yield value


@asynccontextmanager
async def _hub(tmp_path: Path, monkeypatch, endpoint: dict):
    queue = TaskQueue(str(tmp_path / "tasks.db"), mediation_signer=SIGNER).initialize()
    worker = AutonomyWorker(queue)
    checkpoints = CheckpointManager(str(tmp_path / "checkpoints.db"))
    checkpoints.initialize()
    for chat in ("chat-a", "chat-b"):
        checkpoints.create_session_record(chat)
    server = MCPServer("independent", **endpoint, trust="full", options={
        "require_tool_consent": True, "max_chat_spend_usd": 0.50, "tool_costs": {"mutate": 0.25}})
    manager = MCPManager()
    manager.register(server)
    orch = SimpleNamespace(agents={}, autonomy_queue=queue, autonomy=worker, secret_broker=None,
                           intent_log=None, checkpoints=checkpoints, mcp=manager)
    AutonomyCoordinator(orch)._wire_agent_tool_runtime(
        action_kernel=lambda *_a, **_k: Decision(Verdict.GRANT, reason="allowed", tier=2))
    worker.executor = orch.tool_rpc.execute
    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(web, "_save_mcp_config", lambda: None)
    try:
        assert await manager.connect_server("independent"), server.last_error
        await orch.agent_tool_runtime._tool_sync()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=("127.0.0.1", 1)),
                                     base_url="http://localhost") as http:
            yield Hub(tmp_path, http, orch, server)
    finally:
        await manager.close_all()
        checkpoints.close()
        queue.close()


@pytest.mark.asyncio
async def test_only_what_the_owner_allowed_in_that_conversation_reaches_the_server(hub):
    await hub.read("start")

    # Allow once: two approved cards wait for one grant, and one of them runs.
    cards = await hub.ask("chat-a", "once", "once")
    assert (await hub.allow("chat-a", "once")).status_code == 200
    refused = [why for why in await hub.approve(*cards) if why]
    assert len(refused) == 1 and "consent_required" in refused[0]
    assert hub.markers() == ["start", "once"]
    # The card that ran is spent: approving it again starts nothing.
    done = next(card for card in cards if not hub.why(card))
    assert await hub.decide(done, "accept") == 409
    await hub.orch.autonomy.tick()

    # Deny: a refused card stays refused, also while a grant would let the call through.
    [denied] = await hub.ask("chat-a", "denied")
    assert (await hub.allow("chat-a", "session")).status_code == 200
    assert await hub.decide(denied, "reject") == 200
    await hub.orch.autonomy.tick()
    assert await hub.decide(denied, "accept") == 409
    await hub.orch.autonomy.tick()

    # Expire: the owner's time limit for requests passed before the answer.
    hub.orch.autonomy.approval_expiry = lambda: 0.02
    [late] = await hub.ask("chat-a", "late")
    hub.orch.autonomy.approval_expiry = None
    await asyncio.sleep(0.03)
    assert await hub.decide(late, "accept") == 409
    await hub.orch.autonomy.tick()
    assert hub.queue.get(late).status == "expired"
    assert hub.markers() == ["start", "once"]

    # The grant for chat-a covers chat-a only.
    [mine, other] = [*await hub.ask("chat-a", "session"), *await hub.ask("chat-b", "other-chat")]
    ran, stopped = await hub.approve(mine, other)
    assert ran == "" and "consent_required" in stopped
    assert hub.markers() == ["start", "once", "session"]

    # Exceed the budget: chat-a spent its $0.50, and chat-b still has its own.
    [over] = await hub.ask("chat-a", "over-budget")
    assert "spend_limit_exceeded" in (await hub.approve(over))[0]
    assert (await hub.allow("chat-b", "session")).status_code == 200
    assert await hub.approve(*await hub.ask("chat-b", "own-budget")) == [""]

    # Revoke: the approval was already given, and the call still does not leave.
    [revoked] = await hub.ask("chat-b", "revoked")
    assert await hub.decide(revoked, "accept") == 200
    answer = await hub.http.delete(CONSENT, params={"tool": "mutate"})
    assert answer.status_code == 200 and answer.json()["removed"] >= 1
    await hub.orch.autonomy.tick()
    assert "consent_required" in hub.why(revoked)
    assert hub.told("chat-b")[revoked] == hub.told("chat-b")[other] == "execution_failed"

    await hub.read("end")
    assert hub.markers() == ["start", "once", "session", "own-budget", "end"]


@pytest.mark.asyncio
@pytest.mark.parametrize("hub", ["stdlib", "json"], indirect=True)
async def test_consent_ends_with_its_conversation_and_with_the_servers_access(hub):
    await hub.read("start")

    # "Allow once" without a conversation covers one call, whichever chat asks.
    assert (await hub.allow(None, "once")).status_code == 200
    first, second = await hub.approve(*await hub.ask("chat-b", "any-chat", "any-chat-again"))
    assert first == "" and "consent_required" in second

    # A mistyped conversation is refused instead of reported as allowed.
    answer = await hub.allow("chat-typo", "session")
    assert answer.status_code == 404 and answer.json()["error"] == "session_not_found"
    # Naming an instance does not get around that, nor does the instance of an ended conversation.
    digest = next(tool.definition_digest for tool in hub.server.tools if tool.name == "mutate")
    for chat in ("chat-typo", "chat-a"):
        answer = await hub.http.post(CONSENT, json={
            "tool": "mutate", "definition_digest": digest, "duration": "session",
            "session_id": chat, "session_instance": "not-this-one"})
        assert answer.status_code == 404 and answer.json()["error"] == "session_not_found"
    assert hub.server._session_grants == set() and hub.server._once_grants == {}

    # The conversation is deleted and another starts under its id: the old consent is over,
    # for the card that waited and for a new one.
    assert (await hub.allow("chat-a", "session")).status_code == 200
    [waiting] = await hub.ask("chat-a", "ended")
    hub.orch.checkpoints.delete_session_rows("chat-a")
    hub.orch.checkpoints.create_session_record("chat-a")
    [fresh] = await hub.ask("chat-a", "recreated")
    assert all("consent_required" in why for why in await hub.approve(waiting, fresh))

    # A job's card belongs to no conversation, also when the worker is woken from inside one:
    # chat-b's consent does not cover it, and its cost is not chat-b's (which has $0.25 left
    # for the write at the end of this test).
    assert (await hub.allow("chat-b", "session")).status_code == 200
    with session_scope("chat-b"):
        [why] = await hub.approve(await hub.ask_outside_a_chat("job-uncovered"))
        assert "consent_required" in why
    assert (await hub.allow(None, "once")).status_code == 200
    with session_scope("chat-b"):
        assert await hub.approve(await hub.ask_outside_a_chat("job")) == [""]

    # Revoking the whole server also ends a card the owner had already approved.
    assert (await hub.allow("chat-b", "session")).status_code == 200
    [approved] = await hub.ask("chat-b", "server-revoked")
    assert await hub.decide(approved, "accept") == 200
    answer = await hub.http.post("/api/admin/mcp/independent/revoke", json={})
    assert answer.status_code == 200, answer.text
    assert await hub.orch.mcp.connect_server("independent"), hub.server.last_error
    await hub.orch.agent_tool_runtime._tool_sync()
    assert (await hub.allow("chat-b", "session")).status_code == 200  # only the card is old
    await hub.orch.autonomy.tick()
    assert "failed" in hub.why(approved)

    await hub.read("end")
    assert hub.markers() == ["start", "any-chat", "job", "end"]

    # A write whose reply is lost did reach the server: the next turn hears neither
    # "completed" nor "failed", and nothing sends it again.
    [lost] = await hub.ask("chat-b", "lost-write")
    assert "mcp_write_outcome_unknown" in (await hub.approve(lost))[0]
    assert hub.told("chat-b")[lost] == "outcome_unknown"
    await hub.orch.autonomy.tick()
    assert hub.markers() == ["start", "any-chat", "job", "end", "lost-write"]


def test_ci_runs_the_independent_trials_and_cannot_skip_them(tmp_path, monkeypatch):
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["mcp-independent-peer"]
    assert job["if"] == workflow["jobs"]["test-group"]["if"]  # on every pull request too
    assert not job.get("continue-on-error") and not any(s.get("continue-on-error") for s in job["steps"])
    script = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert "--require-hashes \\\n  -r tests/fixtures/mcp_sdk_peer/requirements.lock" in script
    assert 'NERVA_MCP_SDK_PYTHON="$RUNNER_TEMP/mcp-sdk/bin/python" python -m pytest' in script
    for name in ("test_h554_independent_hub", "test_h554_independent_mcp", "test_h555_independent_catalog",
                 "test_h553_independent_stream", "test_h651_mcp_independent_clients"):
        assert f"tests/{name}.py" in script
    lock = (ROOT / "tests/fixtures/mcp_sdk_peer/requirements.lock").read_text(encoding="utf-8")
    assert "\nmcp==1.22.0 \\\n    --hash=sha256:" in lock

    async def start():
        async with sdk_server("stdio", tmp_path, monkeypatch):
            pytest.fail("a missing interpreter was accepted")

    monkeypatch.setenv("NERVA_MCP_SDK_PYTHON", str(tmp_path / "no-such-python"))
    with pytest.raises(AssertionError, match="SDK interpreter is missing"):
        asyncio.run(start())
