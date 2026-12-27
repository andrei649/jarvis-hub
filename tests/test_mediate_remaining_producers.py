"""Under ``enforce`` meeting tasks, media requests, remote room members, messages to other
agents and approved MCP tools still reach the owner, each as a signed card.

The requests go in through the hub's own HTTP routes and tool runtime. Policy, kernel with its
loop breaker, queue, worker and executor are the hub's own; the other machine, the MCP server,
the A2A peer, the channel and the chat turn are stand-ins.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from agents.core import a2a_outbound, room_peers
from agents.core.autonomy.mediation import MediationReceipt
from agents.core.autonomy.queue import TaskQueueError, TaskStatus
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.kernel.budget import LoopDetector
from agents.core.mcp.client import MCPManager, MCPServer
from agents.core.security import taint
from agents.core.security.capability import CapabilityBroker
from tests import test_h658_remote_members as remote
from tests.test_a2a_outbound import FakePeers
from tests.test_mediate_owner_approval_kinds import ADMIN, owner  # noqa: F401 — fixture
from tests.test_research_task_mediation import make_queue  # noqa: F401 — fixture

MCP_TOOL = "mcp__mail__send"


def _rebuild(rig):
    """Wire the hub's executor and tools again, as a start does."""
    rig.worker.executor = AutonomyCoordinator(rig.orch).build_executor().execute


@pytest.fixture
def hub(owner, monkeypatch, tmp_path):  # noqa: F811
    from agents import web
    from agents.core.a2a import A2ARegistry
    from agents.core.channels import send_tool
    from agents.core.routers import a2a

    for flag in ("JARVIS_ROOM_PEERS", "JARVIS_A2A_ENABLED"):
        monkeypatch.setenv(flag, "1")
    monkeypatch.setattr(web, "USER_TOKEN", "usr-producers")

    owner.sent, orch = [], owner.orch
    # another machine's room member
    state = room_peers.RoomPeerService.__init__.__kwdefaults__
    monkeypatch.setitem(state, "state_path", tmp_path / "peers.json")
    monkeypatch.setitem(state, "key_path", tmp_path / "peers_keys.json")
    monkeypatch.setitem(state, "hub_id", remote.HUB_T)
    orch.rooms, orch.capabilities = remote.Rooms(), CapabilityBroker()
    # the owner's A2A peers and one named channel
    registry, peers = A2ARegistry(path=str(tmp_path / "a2a.json")), FakePeers()
    for name in ("alpha", "beta"):
        registry.add_peer(name, name=name.title())
        registry.set_outbound(name, f"https://{name}.example", capabilities=["research"])
    monkeypatch.setattr(a2a, "_a2a_registry", registry)
    monkeypatch.setattr(a2a_outbound.A2AOutbound, "_egress_client", lambda _self: peers.client)
    owner.peers = peers

    async def deliver(_orch, address, text, **_kwargs):
        owner.sent.append((address, text))
        return {"ok": True}

    monkeypatch.setattr(send_tool, "send_to_target", deliver)
    settings = {"channels.directory": {"dev": {"channel": "telegram", "chat_id": -1001}}}
    orch.get_setting = lambda key, default=None: settings.get(key, default)
    orch.channels = {"telegram": SimpleNamespace()}
    # an MCP server the owner trusts with writes
    server = MCPServer("mail", command="mail-mcp", trust="full")

    async def answer(message):
        if message["method"] == "tools/list":
            schema = {"type": "object"}
            return {"result": {"tools": [
                {"name": "send", "inputSchema": schema},
                {"name": "read", "inputSchema": schema, "annotations": {"readOnlyHint": True}}]}}
        owner.sent.append((message["params"]["name"], message["params"]["arguments"]))
        return {"result": {"content": [{"type": "text", "text": "sent"}]}}

    server._send = answer
    owner.mail, orch.mcp = server, MCPManager()
    orch.mcp.register(server)
    orch.loop_detector = LoopDetector()
    _rebuild(owner)
    return owner


async def _offer_mcp_tools(rig):
    """What the start of a chat turn does."""
    await rig.mail._list_tools()
    await rig.orch.agent_tool_runtime._tool_sync()


def _post(rig, path, body):
    return rig.client.post(path, headers=ADMIN, json=body)


def _call(rig, tool, args):
    return _post(rig, "/api/toolrpc/call", {"tool": tool, "args": args}).json()


def _signed(rig, task_id, kind):
    """The card *task_id*: waiting for a person, on a receipt of its own kind."""
    card = rig.queue.get(task_id)
    assert (card.kind, card.status, card.autonomy_level) == (kind, TaskStatus.BLOCKED.value, "ask")
    assert MediationReceipt.from_dict(card.mediation_receipt).kind == kind
    return card


async def _accept(rig, task_id):
    answer = _post(rig, f"/autonomy/tasks/{task_id}/decision", {"action": "accept"})
    assert answer.status_code == 200, answer.text
    await rig.worker.tick(limit=5)
    return rig.queue.get(task_id)


# ── a meeting transcript ─────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_meeting_becomes_signed_cards_and_each_is_written_only_after_an_accept(hub):
    written = []

    async def write(target, action, fields, _credentials):
        written.append((target, action, fields))
        return {"status": "created"}

    hub.orch.writeback._client, hub.orch.writeback._client_injected = SimpleNamespace(write=write), True
    out = _post(hub, "/api/transcripts/ingest", {
        "transcript": "Hello all.\nTODO: Book the room\n- [ ] Send the notes\n",
        "source": "weekly\r\nmeeting"}).json()
    assert [row["queued"] for row in out["items"]] == [True, True] and out["enqueued"] == 2
    first, second = (_signed(hub, row["task_id"], "create_task") for row in out["items"])
    assert first.payload["text"] == "Book the room" and first.payload["untrusted_source"] is True
    assert "Book the room" in first.title and "\n" not in first.title
    await hub.worker.tick(limit=5)
    assert written == []
    done = await _accept(hub, first.id)
    assert done.status == TaskStatus.DONE.value and done.result["mapped_from"] == "create_task"
    assert written == [("todoist", "create_task", {"content": "Book the room"})]
    assert hub.queue.get(second.id).status == TaskStatus.BLOCKED.value


def test_a_long_meeting_is_one_request_to_the_loop_breaker(hub):
    lines = "\n".join(f"TODO: Action number {n}" for n in range(40))
    out = _post(hub, "/api/transcripts/ingest", {"transcript": lines}).json()
    assert out["enqueued"] == 40 and len(hub.queue.list(limit=100)) == 40
    assert hub.orch.loop_detector.status()["tripped"] is False
    # The breaker still counts requests, and an open one refuses every item.
    for n in range(10):
        out = _post(hub, "/api/transcripts/ingest", {"transcript": f"TODO: Another thing {n}\nTODO: And {n}"}).json()
    assert hub.orch.loop_detector.status()["tripped"] is True
    assert out["enqueued"] == 0
    assert all("loop circuit breaker" in row["detail"] for row in out["items"])


def test_a_refused_item_says_why_and_the_rest_are_still_queued(hub):
    text = "TODO: " + "x" * 17_000 + "\nTODO: Book the room"
    out = _post(hub, "/api/transcripts/ingest", {"transcript": text}).json()
    long, short = out["items"]
    assert (long["queued"], long["reason"]) == (False, "request_cannot_be_signed")
    assert short["queued"] is True and out["enqueued"] == 1

    hub.halted = True
    out = _post(hub, "/api/transcripts/ingest", {"transcript": "TODO: Book the room"}).json()
    (row,) = out["items"]
    assert (row["queued"], row["reason"]) == (False, "approval_queue_refused")
    assert "kill-switch" in row["detail"] and len(hub.queue.list()) == 1


# ── images and video ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["thumbnail", "video"])
async def test_a_cloud_media_request_waits_as_a_signed_card_and_never_claims_a_result(hub, kind):
    prompt = "a boat\nat dawn " + "with light " * 20
    answer = _post(hub, "/api/media/generate", {"kind": kind, "prompt": prompt, "cloud": True})
    assert (answer.status_code, answer.json()["reason"]) == (202, "approval_required"), answer.text
    card = _signed(hub, answer.json()["task_id"], f"media.{kind}")
    assert card.payload["prompt"] == prompt and "…" in card.title
    done = await _accept(hub, card.id)
    # No provider makes one from this card: it says so, and no language model writes about it.
    assert (done.result["status"], done.result["reason"]) == ("refused", "no_provider_for_this_card")
    assert kind in done.result["detail"] and hub.outside == []


@pytest.mark.asyncio
async def test_an_image_asked_for_through_the_manager_waits_too_and_a_refusal_is_an_answer(hub):
    from agents.core.media_gen import MediaGenManager
    from agents.core.routers._component import task_intake

    media = MediaGenManager(enqueue=task_intake(hub.orch))
    out = await media.generate("image", "a harbor", cloud=True)
    assert out["reason"] == "approval_required"
    _signed(hub, out["task_id"], "media.image")

    out = await media.generate("image", "x" * 17_000, cloud=True)
    assert (out["ok"], out["reason"]) == (False, "request_cannot_be_signed") and "Shorten" in out["detail"]
    hub.halted = True
    answer = _post(hub, "/api/media/generate", {"kind": "video", "prompt": "a harbor", "cloud": True})
    assert (answer.status_code, answer.json()["reason"]) == (422, "approval_queue_refused")
    assert len(hub.queue.list()) == 1


# ── a room member on another machine ─────────────────────────────────────────────────────

def _room_tool(rig):
    calls = []

    async def room_write(args):
        calls.append(dict(args))
        return {"written": args.get("text", "")}

    rig.orch.tool_rpc.register_tool("room_write", room_write, gated=True)
    return calls


def _invite(rig, tools=("room_write",)):
    return _post(rig, "/api/room-peers/invitations", {
        "room_id": "room1", "member_id": "ana", "tools": list(tools), "target_url": remote.TARGET_URL})


@pytest.mark.asyncio
async def test_a_remote_member_is_invited_confirmed_and_heard_on_three_signed_cards(hub, tmp_path):
    from agents import web

    calls = _room_tool(hub)
    invited = _invite(hub).json()
    assert invited["ok"] is True, invited
    _signed(hub, invited["task_id"], "roompeer.invite")
    invitation = f"/api/room-peers/invitations/{invited['invitation']['id']}/bundle"
    assert _post(hub, invitation, {}).status_code == 409          # not before the owner's yes
    assert (await _accept(hub, invited["task_id"])).result["status"] == "ok"

    member = remote._hub(tmp_path, "m", remote.HUB_M, time.time,
                         remote.AsgiTransport({remote.TARGET_URL: web.app}))
    link = await member.svc.join(_post(hub, invitation, {}).json()["bundle"])
    (confirm,) = [task for task in hub.queue.list() if task.kind == "roompeer.confirm"]
    _signed(hub, confirm.id, "roompeer.confirm")
    early = await member.svc.remote_call(link["id"], "room_write", {"text": "too early"})
    assert early["reason"] == "membership_pending_confirmation"
    assert (await _accept(hub, confirm.id)).result["status"] == "ok"

    asked = await member.svc.remote_call(link["id"], "room_write", {"text": "hello from outside"})
    assert asked["reason"] == "approval_required", asked
    card = _signed(hub, asked["task_id"], "roompeer.call")
    assert card.origin == "inbound" and card.agent.startswith("roommember:room1:ana@")
    assert taint.is_tainted(card.payload) and card.payload["args"] == {"text": "hello from outside"}
    assert calls == []
    done = await _accept(hub, card.id)
    assert done.result["status"] == "ok" and calls == [{"text": "hello from outside"}]
    assert hub.queue.verified_mediation_stats()["governed"] == 3

    # A call the queue refuses is a named reason for the member, and a revoked member's
    # waiting card is withdrawn.
    huge = await member.svc.remote_call(link["id"], "room_write", {"text": "x" * 17_000})
    assert huge["reason"] == "request_cannot_be_signed", huge
    waiting = await member.svc.remote_call(link["id"], "room_write", {"text": "one more"})
    (row,) = hub.orch.room_peers.status()["members"]
    assert hub.client.delete(f"/api/room-peers/members/{row['id']}", headers=ADMIN).status_code == 200
    assert hub.queue.get(waiting["task_id"]).status == TaskStatus.REJECTED.value
    assert len(calls) == 1


def test_an_invitation_the_queue_refuses_is_a_named_reason_and_leaves_nothing(hub):
    _room_tool(hub)
    hub.halted = True
    answer = _invite(hub)
    assert (answer.status_code, answer.json()["reason"]) == (503, "approval_queue_refused")
    assert "kill-switch engaged" in answer.json()["detail"]
    assert hub.queue.list() == [] and hub.orch.room_peers.status()["invitations"] == []


def test_an_invitation_with_many_tools_fits_its_card_and_lists_them_all(hub):
    names = [f"room_tool_with_a_rather_long_name_{n:02d}" for n in range(30)]
    for name in names:
        hub.orch.tool_rpc.register_tool(name, lambda _args: {}, gated=True)
    card = _signed(hub, _invite(hub, names).json()["task_id"], "roompeer.invite")
    assert "…" in card.title and card.payload["policy"]["tools"] == sorted(names)


# ── other agents, a named channel, MCP tools ─────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("tool, args", [
    ("a2a_call", {"agent": "alpha", "message": "hi"}),
    ("a2a_orchestrate", {"goal": "hi", "message": "hi", "capability": "research"}),
    ("channel_send", {"channel": "#dev", "text": "the build is green"}),
    (MCP_TOOL, {"to": "x", "ratio": 0.5}),
])
async def test_an_approved_tool_call_runs_once_on_its_own_receipt(hub, tool, args):
    await _offer_mcp_tools(hub)
    asked = _call(hub, tool, args)
    assert asked["reason"] == "approval_required", asked
    _signed(hub, asked["task_id"], f"toolrpc.{tool}")
    await hub.worker.tick(limit=5)
    assert hub.sent == [] and hub.peers.requests == []

    done = await _accept(hub, asked["task_id"])
    assert done.result["status"] == "ok", done.result
    reached = {
        "a2a_call": {"alpha.example"}, "a2a_orchestrate": {"alpha.example", "beta.example"},
    }.get(tool, set())
    assert set(hub.peers.hosts()) == reached
    assert hub.sent == {"channel_send": [("#dev", "the build is green")],
                        MCP_TOOL: [("send", args)]}.get(tool, [])
    before = (list(hub.sent), len(hub.peers.requests))
    await hub.worker.tick(limit=5)
    assert (await hub.worker.executor(done))["status"] == "refused"
    assert (hub.sent, len(hub.peers.requests)) == before


@pytest.mark.asyncio
async def test_only_a_tool_registered_right_now_as_gated_is_admitted(hub):
    kind = f"toolrpc.{MCP_TOOL}"
    assert hub.queue.classify_mediation(kind) is None           # nothing connected yet
    await _offer_mcp_tools(hub)
    assert hub.queue.classify_mediation(kind) is True
    refused = ("toolrpc.mcp__mail__read", "toolrpc.mcp__mail__other", kind + ".extra", kind.upper(),
               f"tool.rpc.{MCP_TOOL}", MCP_TOOL, "toolrpc.", "toolrpc.image_generate",
               "toolrpc.never_registered")
    for other in refused:
        assert hub.queue.classify_mediation(other) is None, other
        with pytest.raises(TaskQueueError, match="requires mediation"):
            hub.worker.govern_enqueue("jarvis", other, "Card", {})
    # The admitted kind has no way around its receipt either.
    with pytest.raises(TaskQueueError, match="requires mediation"):
        hub.queue.enqueue("jarvis", kind, "Card", {})
    assert hub.queue.list() == []
    await hub.orch.tool_rpc.unregister_tool(MCP_TOOL)
    assert hub.queue.classify_mediation(kind) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [f"toolrpc.{MCP_TOOL}", "toolrpc.channel_send", "roompeer.call", "media.video"])
async def test_the_same_kind_proposed_from_elsewhere_waits_for_a_person_too(hub, kind):
    """The policy alone would approve ``..._send`` and ``..._call`` in its automatic mode."""
    await _offer_mcp_tools(hub)
    payload = {"tool": MCP_TOOL, "args": {"to": "x"}, "target": MCP_TOOL}
    posted = _post(hub, "/autonomy/tasks", {"agent": "jarvis", "kind": kind, "title": "Card",
                                            "payload": payload}).json()["task"]
    _signed(hub, posted["id"], kind)
    _signed(hub, hub.worker.govern_enqueue("jarvis", kind, "Card", payload, autonomy_level="act"), kind)
    await hub.worker.tick(limit=5)
    assert hub.sent == []


@pytest.mark.asyncio
async def test_a_card_approved_across_a_restart_runs_and_a_changed_or_missing_one_does_not(hub):
    await _offer_mcp_tools(hub)
    kept, forged, late = (_call(hub, MCP_TOOL, {"to": to})["task_id"] for to in ("a", "b", "c"))
    for task_id in (kept, forged):
        assert _post(hub, f"/autonomy/tasks/{task_id}/decision", {"action": "accept"}).status_code == 200
    # The hub starts again: its queue looks at every row before any MCP tool is registered.
    _rebuild(hub)
    assert hub.queue.classify_mediation(f"toolrpc.{MCP_TOOL}") is None
    assert hub.queue.scan_unmediated_tasks() == []
    hub.queue._conn.execute("UPDATE tasks SET payload=replace(payload, '\"b\"', '\"z\"') WHERE id=?", (forged,))
    hub.queue._conn.commit()
    assert hub.queue.scan_unmediated_tasks() == [forged]
    await hub.worker.tick(limit=5)
    assert hub.queue.get(kept).result["status"] == "ok" and hub.sent == [("send", {"to": "a"})]
    # The owner removes the server: the last card is answered, not quarantined.
    hub.orch.mcp.servers.clear()
    _rebuild(hub)
    done = await _accept(hub, late)
    assert (done.result["status"], done.result["reason"]) == ("failed", "tool_not_allowed"), done
    assert len(hub.sent) == 1


@pytest.mark.parametrize("kind", ["create_task", "media.image", "media.thumbnail", "media.video",
                                  "roompeer.invite", "roompeer.confirm", "roompeer.call"])
def test_a_kind_that_only_resembles_one_of_these_stays_refused(hub, kind):
    assert hub.queue.classify_mediation(kind) is True
    for other in (f"{kind}.extra", kind.upper(), f"{kind}s", kind.split(".")[0] + ".unknown"):
        assert hub.queue.classify_mediation(other) is None, other
        with pytest.raises(TaskQueueError, match="requires mediation"):
            hub.worker.govern_enqueue("jarvis", other, "Card", {})
    assert hub.queue.list() == []


@pytest.mark.asyncio
async def test_the_same_requests_still_wait_for_the_owner_with_mediation_off(
    make_queue, hub, monkeypatch  # noqa: F811
):
    """The routes no longer use the raw queue, so the mode most hubs run is checked too."""
    queue, _signer = make_queue("off")
    monkeypatch.setattr(hub.worker, "queue", queue)
    hub.queue = hub.orch.autonomy_queue = queue
    _rebuild(hub)
    await _offer_mcp_tools(hub)
    asked = [
        _post(hub, "/api/transcripts/ingest", {"transcript": "TODO: Book the room"}).json()["items"][0],
        _post(hub, "/api/media/generate", {"kind": "video", "prompt": "a boat", "cloud": True}).json(),
        _call(hub, MCP_TOOL, {"to": "x"}),
    ]
    cards = [queue.get(row["task_id"]) for row in asked]
    assert [card.kind for card in cards] == ["create_task", "media.video", f"toolrpc.{MCP_TOOL}"]
    assert {(card.status, card.autonomy_level) for card in cards} == {("blocked", "ask")}
    assert {card.mediation_receipt for card in cards} == {None}
