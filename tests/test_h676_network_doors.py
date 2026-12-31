"""H676 — every door nobody answers at has a queue-or-deny rule, and the owner sets it.

``tests/test_h676_unattended_approvals.py`` pins the scheduler's own labels. This file is the
rest: a webhook, a website visitor, an API or MCP client, a room member, another agent, and the
owner's own work that runs with nobody watching. One real hub is booted; each request enters
through its real route. The model's answer is the only stand-in: it asks the hub's real
write-back broker for a GitHub issue, the way a plugin or a tool does during a turn.
"""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core.action_origin import (
    INTERNAL_TURN_CHANNELS,
    OPERATOR_TURN_CHANNELS,
    current_unattended_door,
)
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import UnattendedRefused
from agents.core.kernel import Action, Verdict, authorize, unattended
from agents.core.kernel.unattended import CHANNEL_DOORS, TURN_DOORS, through_door

ADMIN = {"X-Admin-Token": "test-admin-secret"}
SETTING = unattended.SETTING
ROOT = Path(__file__).resolve().parent.parent


class Hub:
    def __init__(self, client, orch, api_store):
        self.client, self.orch, self.api_store = client, orch, api_store
        self.asked, self.doors, self.calls = [], [], 1

    def step(self, channel):
        """What the model's turn does: ask the real broker, once per call it makes."""
        self.doors.append(current_unattended_door())
        for _ in range(self.calls):
            self.asked.append(self.orch.writeback.request(
                "github", "create_issue", {"repo": "acme/widgets", "title": f"Asked from {channel}"}))
        return "done"

    def cards(self):
        rows = self.client.get("/autonomy/tasks?status=blocked&limit=200", headers=ADMIN).json()["tasks"]
        return [row for row in rows if row["kind"] == "writeback.github.create_issue"]

    def policy(self, value):
        return self.client.put("/api/admin/settings/security", json={"values": {"unattended_policy": value}},
                               headers=ADMIN)

    def refusals(self):
        return [row for row in self.orch.intent_log.list(limit=10_000) if "unattended" in json.dumps(row, default=str)]

    def rpc(self, headers):
        # A stored change reloads these. With a token the program is known by its token (H651, its own tests).
        self.orch._runtime_settings.update({"mcp.server_enabled": True, "mcp.oauth_required": False})
        return self.client.post("/api/mcp/server/rpc", headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "ask_jarvis", "arguments": {"text": "open an issue"}}})

    def hook(self, **body):
        reply = self.client.post("/api/webhooks", json={"target": "jarvis", **body}, headers=ADMIN)
        assert reply.status_code == 200, reply.text
        return reply.json()


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    from agents import web
    from agents.core import idempotency
    from agents.core.app_state import get_orch
    from agents.core.openai_api import policy as api_policy
    from agents.core.openai_api.store import OpenAIApiStore, set_store
    from agents.core.routers import webhooks as router
    from agents.core.webhooks import WebhookStore

    patch = pytest.MonkeyPatch()
    folder = tmp_path_factory.mktemp("h676")
    patch.setenv("JARVIS_LLM_WARMUP", "0")
    patch.setenv("JARVIS_ACTION_KERNEL", "0")
    patch.setattr(web, "ADMIN_TOKEN", "test-admin-secret")
    patch.setattr(web, "USER_TOKEN", "test-user-secret")
    patch.setattr(router, "_webhook_store", WebhookStore(path=folder / "webhooks.json"))
    before = idempotency._store
    idempotency.set_store(idempotency.IdempotencyStore(folder / "idempotency.db"))
    api_store = OpenAIApiStore(folder / "openai_api.db")
    set_store(api_store)
    api_policy.GATE.reset()
    with TestClient(web.app) as client:
        orch = get_orch()
        hub = Hub(client, orch, api_store)

        async def turn(text, channel, *_args):
            return hub.step(channel)

        async def stream(text, channel, on_token, *_args):
            reply = hub.step(channel)
            await on_token(reply)
            return reply

        patch.setattr(orch, "_handle_input", turn)
        patch.setattr(orch, "_handle_input_stream", stream)
        patch.setattr(orch.autonomy, "executor", None)
        kept = dict(orch._runtime_settings)
        from agents.core import settings_db

        settings_db.put_category("openai_api", {"enabled": True})
        try:
            yield hub
        finally:
            settings_db.put_category("openai_api", {"enabled": False})
            settings_db.put_category("security", {"unattended_policy": {}})
            orch._runtime_settings.clear()
            orch._runtime_settings.update(kept)
    set_store(None)
    idempotency.set_store(before)
    patch.undo()


@pytest.fixture
def hub(running, monkeypatch):
    def clean():
        assert running.policy({}).status_code == 200
        for row in running.cards():
            running.orch.autonomy_queue.transition(row["id"], "rejected", decided_by="test", decision="clean")
    clean()
    running.asked, running.doors, running.calls = [], [], 1
    yield running
    clean()


# ── one real entrance per door ───────────────────────────────────────────────

def webhook_agent(hub):
    hook = hub.hook()
    return hub.client.post(f"/api/webhooks/{hook['id']}", json={"text": "hi"}, headers={"X-Webhook-Token": hook["token"]})


def webhook_workflow(hub):
    from agents.core.workflows.pipeline import Pipeline, WorkflowStep

    hub.orch.workflow_registry.register(Pipeline(id="h676", name="h676", description="", steps=[
        WorkflowStep(id="one", agent_id="jarvis", prompt_template="{_input}")]))
    hook = hub.hook(target="h676", target_type="workflow")
    return hub.client.post(f"/api/webhooks/{hook['id']}", json={"text": "hi"}, headers={"X-Webhook-Token": hook["token"]})


def widget(hub):
    token = hub.client.post("/api/admin/widgets", json={}, headers=ADMIN).json()["widget"]["token"]
    return hub.client.post(f"/api/widget/{token}/message", json={"message": "hi"})


def _api(hub, *, owner, stream=False):
    key, _record = hub.api_store.issue("client", owner=owner)
    return hub.client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json={
        "model": "nerva", "stream": stream, "messages": [{"role": "user", "content": "hi"}]})


def api_guest(hub):
    return _api(hub, owner=False)


def api_guest_stream(hub):
    return _api(hub, owner=False, stream=True)


def api_owner(hub):
    return _api(hub, owner=True)


def mcp_guest(hub):
    return hub.rpc({"X-User-Token": "test-user-secret"})


def mcp_owner(hub):
    return hub.rpc(ADMIN)


def room_satellite(hub):
    """H534: somebody in a room with a paired satellite asks, over the hub's own port for them."""
    import tempfile
    from types import SimpleNamespace

    from tests.support import room_satellites as rooms

    service, port = hub.client.app.state.room_voice, rooms.free_port()
    key = rooms.pair(hub.client, ADMIN, "kitchen", "Kitchen", speaks=False)
    rooms.open_port(hub.client, ADMIN, port)
    try:
        rooms.until(lambda: service.state == "listening" and service._address[1] == port)
        with tempfile.TemporaryDirectory() as folder:
            done = rooms.satellite(Path(folder), port, "kitchen", key, "--ask", "hi")
    finally:
        service.unpair("kitchen")
        hub.client.put("/api/admin/settings/voice", json={"values": {"wyoming_enabled": False}}, headers=ADMIN)
    return SimpleNamespace(status_code=200 if done == 0 else 500, text="")


ENTRANCES = [(webhook_agent, "webhook"), (webhook_workflow, "webhook"), (widget, "widget"),
             (room_satellite, "satellite"), (api_guest, "api-guest"), (api_guest_stream, "api-guest"), (api_owner, "api-owner"),
             (mcp_guest, "mcp-guest"), (mcp_owner, "mcp-owner")]
each_entrance = pytest.mark.parametrize(("enter", "door"), ENTRANCES, ids=[enter.__name__ for enter, _ in ENTRANCES])


@each_entrance
def test_each_network_door_is_queued_or_denied_as_the_owner_set(hub, enter, door):
    reply = enter(hub)
    assert reply.status_code == 200, reply.text
    assert hub.doors == [door]
    assert [out["queued"] for out in hub.asked] == [True]
    [card] = hub.cards()
    assert card["status"] == "blocked" and TURN_DOORS[door].description in card["title"]
    # nobody answers: a worker tick runs nothing and approves nothing
    hub.client.portal.call(hub.orch.autonomy.tick)
    assert hub.orch.autonomy_queue.get(card["id"]).status == "blocked"

    before = len(hub.refusals())
    assert hub.policy({door: "deny"}).status_code == 200
    assert enter(hub).status_code == 200
    refused = hub.asked[-1]
    assert refused["ok"] is False and refused["reason"] == "unattended_origin_denied"
    assert SETTING in refused["detail"] and "nothing was queued" in refused["detail"]
    assert [row["id"] for row in hub.cards()] == [card["id"]]          # no second card
    assert len(hub.refusals()) == before + 1                           # and it left an audit row


def test_a_door_set_to_deny_leaves_the_others_alone(hub):
    assert hub.policy({"webhook": "deny"}).status_code == 200
    assert webhook_agent(hub).status_code == widget(hub).status_code == 200
    assert [out["ok"] for out in hub.asked] == [False, True]


@pytest.mark.parametrize("action_kernel", [False, True])
def test_the_owner_at_the_screen_is_no_unattended_door(hub, monkeypatch, action_kernel):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", str(int(action_kernel)))
    assert hub.policy(dict.fromkeys(TURN_DOORS, "deny")).status_code == 200
    assert hub.client.post("/chat", json={"message": "open an issue"}, headers=ADMIN).status_code == 200
    assert hub.doors == [""] and hub.asked[0]["ok"] is True and hub.asked[0]["queued"] is True
    assert " — asked by " not in hub.cards()[0]["title"]


@pytest.mark.parametrize("choice", ["queue", "deny"])
def test_with_the_action_kernel_on_a_webhook_is_queued_or_denied_the_same(hub, monkeypatch, choice):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    assert hub.policy({"webhook": choice}).status_code == 200
    webhook_agent(hub)
    [out] = hub.asked
    if choice == "queue":
        assert out["queued"] is True and len(hub.cards()) == 1
    else:
        assert out["ok"] is False and SETTING in out["detail"] and hub.cards() == []
        assert out["reason"] == "unattended_origin_denied"


@pytest.mark.parametrize("door", ["webhook", "job-turn"])
def test_a_closed_door_has_one_code_and_one_sentence_at_every_broker_with_the_kernel_on_and_off(hub, monkeypatch, door):
    orch = hub.orch
    orch.node_mesh.register_node("shed", ["light.set"])
    thread = orch.channel_inbox.record_inbound("telegram", "Hello", sender="A guest", metadata={"chat_id": 4242})["thread_id"]
    orch.tool_rpc.register_tool("door_probe", lambda _args: {}, gated=True)
    asks = {
        "writeback": lambda: orch.writeback.request("github", "create_issue", {"repo": "acme/widgets", "title": "Asked by a job"}),
        "social": lambda: orch.social.request("x", "post", {"text": "Asked by a job"}),
        "call": lambda: orch.call_broker.request("+40700000000", "Asked by a job"),
        "node": lambda: orch.node_mesh.dispatch("shed", "light.set"),
        "reply": lambda: orch.channel_replies.request(thread, "Asked by a job"),
    }

    if door == "job-turn":      # the owner's own work: with the kernel on, the owner's policy lets these three through
        for name in ("social", "call", "reply"):
            del asks[name]

    async def answers():
        with through_door(door):
            said = {name: ask() for name, ask in asks.items()}
            said["tool"] = await orch.tool_rpc.handle({"tool": "door_probe", "args": {}})
        return {name: (answer["ok"], answer.get("reason"), answer.get("detail")) for name, answer in said.items()}

    assert hub.policy({door: "deny"}).status_code == 200
    try:
        off = hub.client.portal.call(answers)
        monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
        assert hub.client.portal.call(answers) == off
    finally:
        orch.tool_rpc._tools.pop("door_probe")
        orch.node_mesh.revoke("shed")
    assert {(ok, reason) for ok, reason, _detail in off.values()} == {(False, "unattended_origin_denied")}
    assert all(SETTING in detail and "nothing was queued" in detail for _ok, _reason, detail in off.values())


def test_an_outside_door_that_asks_too_often_is_refused_alone_and_the_owner_goes_on(hub, monkeypatch):
    """Eleven requests of one kind in a minute open the hub's loop breaker, which refuses the owner's work too."""
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    hub.orch.loop_detector.reset()
    hub.calls = 25
    webhook_agent(hub)
    taken = [out["ok"] for out in hub.asked]
    assert taken == sorted(taken, reverse=True) and 5 <= sum(taken) <= 10, hub.asked
    assert "too often within a minute" in hub.asked[-1]["reason"] and hub.orch.loop_detector.tripped is False
    hub.calls = 1
    widget(hub)
    assert hub.client.post("/chat", json={"message": "open an issue"}, headers=ADMIN).status_code == 200
    assert [out["ok"] for out in hub.asked[-2:]] == [True, True]


def test_an_outside_door_cannot_fill_the_inbox(hub, monkeypatch):
    monkeypatch.setattr(unattended, "MAX_WAITING", 3)
    hub.calls = 5
    webhook_agent(hub)
    assert [out["ok"] for out in hub.asked] == [True, True, True, False, False]
    assert "already wait" in hub.asked[-1]["detail"] and len(hub.cards()) == 3
    hub.calls = 1
    widget(hub)                                       # another door has room of its own
    assert hub.asked[-1]["ok"] is True
    # an answer makes room again
    first = next(card for card in hub.cards() if "webhook" in card["title"])
    reply = hub.client.post(f"/autonomy/tasks/{first['id']}/decision", json={"action": "reject"}, headers=ADMIN)
    assert reply.status_code == 200
    webhook_agent(hub)
    assert hub.asked[-1]["ok"] is True


# ── the setting ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", [{"webhook": "allow"}, {"webhook": "approve"}, {"webhook": True}, {"webhok": "deny"},
                                   ["webhook"], "deny", {"webhook": ["deny"]}])
def test_nothing_but_queue_or_deny_for_a_known_door_can_be_stored(hub, value):
    assert hub.policy({"widget": "deny"}).status_code == 200
    assert hub.policy(value).status_code in (400, 422)
    assert hub.orch.get_setting(SETTING) == {"widget": "deny"}


@pytest.mark.parametrize("stored", ["", [], {"webhook": "allow"}, {"nowhere": "queue"}, "raises"])
def test_a_stored_choice_that_cannot_be_read_refuses(hub, monkeypatch, stored):
    def read():
        if stored == "raises":
            raise OSError("no store")
        return stored

    monkeypatch.setattr(hub.orch.autonomy, "unattended_policy", read)
    webhook_agent(hub)
    assert hub.asked[0]["ok"] is False and "cannot be read" in hub.asked[0]["detail"] and hub.cards() == []


def test_a_pull_request_is_not_reviewed_when_its_draft_could_not_wait_for_the_owner(hub):
    """No model reads the change for a draft that would be refused, and the sender hears why."""
    from agents.core import webhook_review

    pull = webhook_review.PullRequest(repo="acme/widgets", number=1, base="a" * 40, head="b" * 40, title="t", description="")

    async def review():
        return await webhook_review.review(hub.orch, {"id": "h", "target": "jarvis"}, pull)

    assert hub.policy({"webhook": "deny"}).status_code == 200
    with pytest.raises(webhook_review.ReviewFailed) as refused:
        hub.client.portal.call(review)
    assert SETTING in refused.value.reason
    with pytest.raises(webhook_review.ReviewFailed, match="draft could not be queued"):
        webhook_review.draft(hub.orch, "h", pull, "a review", "jarvis")
    assert hub.policy({"webhook": "queue"}).status_code == 200
    card = hub.orch.autonomy_queue.get(webhook_review.draft(hub.orch, "h", pull, "a review", "jarvis"))
    assert card.status == "blocked" and "asked by a webhook delivery" in card.title
    hub.orch.autonomy_queue.transition(card.id, "rejected", decided_by="test", decision="clean")


# ── the other queue: what an MCP server asks during a tool call ──────────────

async def _mcp_server_asks(hub, door):
    """A tool call through *door* whose server asks for a model completion, over the real client."""
    from agents.core.mcp.host_requests import MCPHost
    from tests import test_h553_mcp_http_host_requests as h553

    cards = hub.orch.action_approvals
    server = h553.SamplingHub()
    manager, client = h553._server(server, "ask", MCPHost(approvals=lambda: cards))
    known = {card["id"] for card in cards.list()}
    assert await client.connect()
    with through_door(door):
        call = asyncio.create_task(client.call_tool("ask", {}))
    try:
        for _ in range(300):
            new = [card for card in cards.list() if card["id"] not in known]
            if new or call.done():
                break
            await asyncio.sleep(0.01)
        for card in new:                       # answered here, so that no test waits for the time limit
            cards.decide(card["id"], False, by="test")
        await asyncio.wait_for(call, 5)
    finally:
        await manager.close_all()
    return new, server.answers[0]["error"]["message"]


@pytest.mark.parametrize("door", ["webhook", "job-turn"])
def test_an_mcp_servers_question_is_a_card_or_refused_at_once(hub, monkeypatch, door):
    monkeypatch.setenv("JARVIS_MCP_HTTP_CLIENT", "1")
    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
    cards, _answer = hub.client.portal.call(_mcp_server_asks, hub, door)
    assert [card["tool"] for card in cards] == ["mcp.sampling"]

    before = len(hub.refusals())
    assert hub.policy({door: "deny"}).status_code == 200
    cards, answer = hub.client.portal.call(_mcp_server_asks, hub, door)
    assert cards == [] and "unattended_origin_denied" in answer
    assert len(hub.refusals()) == before + 1


def test_an_mcp_servers_form_is_declined_at_a_closed_door_and_a_proposal_still_waits(hub, monkeypatch):
    from agents.core.mcp.host_requests import ElicitationConfig, MCPHost

    monkeypatch.setattr("agents.core.estop.is_engaged", lambda: False)
    assert hub.policy({"loop": "deny"}).status_code == 200
    cards = hub.orch.action_approvals
    before = [card["id"] for card in cards.list()]
    server = SimpleNamespace(name="remote", elicitation=ElicitationConfig(enabled=True))

    async def ask():
        with through_door("loop"):
            return await asyncio.wait_for(MCPHost(approvals=lambda: cards).handle(server, "elicitation/create", {
                "message": "Your name?", "requestedSchema": {"type": "object", "properties": {"name": {"type": "string"}}}}), 5)

    assert hub.client.portal.call(ask) == {"result": {"action": "decline"}}
    assert [card["id"] for card in cards.list()] == before
    with through_door("loop"):                 # a text to review asks for no permission to run
        card = cards.request({"tool": "skill.patch", "args": {}})
    assert card["status"] == "pending"
    cards.decide(card["id"], False, by="test")


# ── the owner's own work, with nobody watching ───────────────────────────────

async def _agent_heartbeat(hub):
    async def beat(orchestrator=None):
        return hub.step("heartbeat")

    hub.orch.agents["h676"] = SimpleNamespace(has_heartbeat=True, _heartbeat_config={}, run_heartbeat=beat)
    try:
        await hub.orch.run_heartbeat("h676")
    finally:
        del hub.orch.agents["h676"]


async def _conversation_heartbeat(hub):
    from agents.core import session_heartbeat
    from agents.core.commands import Principal

    with suppress(session_heartbeat.HeartbeatRefused):       # the stand-in reply is not saved anywhere
        await session_heartbeat.run_turn(hub.orch, "h676-beat", {"prompt": "hi", "agent": "jarvis", "channel": "web"},
                                         Principal(channel="web", sender="owner", admin=True))


async def _job_turn(hub):
    async def process_detailed(prompt, agent, channel):
        return hub.step(channel), None

    runner, router = hub.orch.jobs, hub.orch.llm_router
    had, router._local_available = router._local_available, True      # the model is the stand-in above
    kept, hub.orch.process_detailed = hub.orch.process_detailed, process_detailed
    job = runner.create(name="h676", schedule_text="every 2 hours",
                        action={"type": "ask", "prompt": "look around", "deliver": False})
    try:
        run = await runner.fire(job.id)
        assert run.status == "ok", run.summary
    finally:
        hub.orch.process_detailed, router._local_available = kept, had
        runner.store.delete(job.id)


OWN_WORK = [(_agent_heartbeat, "heartbeat"), (_conversation_heartbeat, "heartbeat"), (_job_turn, "job-turn")]


@pytest.mark.parametrize(("work", "door"), OWN_WORK, ids=[work.__name__ for work, _ in OWN_WORK])
def test_the_owners_unwatched_work_queues_a_card_or_is_refused(hub, work, door):
    hub.client.portal.call(work, hub)
    assert hub.doors == [door] and hub.asked[0]["queued"] is True
    [card] = hub.cards()
    assert card["status"] == "blocked"
    assert hub.policy({door: "deny"}).status_code == 200
    hub.client.portal.call(work, hub)
    assert hub.asked[1]["reason"] == "unattended_origin_denied" and SETTING in hub.asked[1]["detail"]
    assert [row["id"] for row in hub.cards()] == [card["id"]]


async def test_a_chat_loop_and_a_board_task_name_their_doors(tmp_path, monkeypatch):
    from agents.core.kanban.worker_runner import run_worker_turn
    from agents.core.session_loops import run_tick
    from tests import test_g2_session_commands as loops
    from tests import test_hermes_kanban_worker_runner as board

    doors = []
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    orch = loops._LoopOrch(["looked"], tmp_path)
    answer = orch.handle_input

    async def handle_input(*args, **kwargs):
        doors.append(current_unattended_door())
        return await answer(*args, **kwargs)

    orch.handle_input = handle_input
    await loops._set(orch, "/loop 5m look around")
    loops._due()
    assert (await run_tick(orch, "s-loop"))["ran"]

    monkeypatch.setattr("agents.core.power.hold_for_turn", lambda _orch: False)
    worker, _seen = board.real_orchestrator()
    call = worker._call_agents_parallel

    async def call_agents(*args):
        doors.append(current_unattended_door())
        return await call(*args)

    worker._call_agents_parallel = call_agents
    with board.kanban_scope(board.claimed_scope(tmp_path)):
        await run_worker_turn(worker, prompt="work", agent_id="builder", session_id="worker-session")
    assert doors == ["loop", "board"]


@pytest.mark.parametrize("own", [door for door, found in TURN_DOORS.items() if found.own_work])
def test_what_the_owners_policy_lets_through_still_runs_for_the_owners_own_work(hub, own):
    """A request that needs no answer is not a request to an absent operator."""
    def ask(origin="generated"):
        with through_door(own):
            return hub.orch.autonomy.govern_enqueue("jarvis", "monitor.check", "Look", {}, 0, "act", origin)

    assert hub.policy({own: "deny"}).status_code == 200
    assert hub.orch.autonomy_queue.get(ask()).status == "approved"
    with pytest.raises(UnattendedRefused, match="as security.unattended_policy says"):
        ask(origin="inbound")


# ── the kernel, for every door ───────────────────────────────────────────────

OUTSIDE = [name for name, door in TURN_DOORS.items() if not door.own_work]


@pytest.mark.parametrize("door", OUTSIDE)
@pytest.mark.parametrize(("choice", "verdict"), [({}, Verdict.QUEUE), ("deny", Verdict.DENY), ("junk", Verdict.DENY)])
def test_the_kernel_never_grants_an_outside_door_on_the_policy_alone(door, choice, verdict):
    policy = {door: "deny"} if choice == "deny" else choice
    action = Action(kind="kg.write", payload={"risk_tier": 1}, origin="generated")     # the policy grants this
    assert authorize(action, policy=AutonomyPolicy()).verdict is Verdict.GRANT
    with through_door(door):
        decision = authorize(action, policy=AutonomyPolicy(), unattended_policy=lambda: policy)
    assert decision.verdict is verdict and decision.reason.startswith("unattended origin (")


@pytest.mark.parametrize("choice", ["queue", "deny"])
def test_a_door_that_is_not_in_the_table_is_refused_everywhere(hub, choice):
    action = Action(kind="kg.write", payload={"risk_tier": 1})
    with through_door("back-window"):
        assert authorize(action, policy=AutonomyPolicy()).verdict is Verdict.DENY
        with pytest.raises(UnattendedRefused, match="not in the table"):
            hub.orch.autonomy.govern_enqueue("jarvis", "monitor.check", "Look", {}, 0, "act")


def test_a_page_a_denied_turn_reads_is_still_read(monkeypatch):
    """The network check lets a verdict of ``queue`` pass: it never files a card, so there is
    no request for the owner's ``deny`` to refuse."""
    from agents.core.kernel.binding import make_action_kernel, make_egress_kernel_hook

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    orch = SimpleNamespace(autonomy_policy=AutonomyPolicy(), get_setting=lambda _key, _default: {"webhook": "deny"})
    hook = make_egress_kernel_hook(lambda: make_action_kernel(orch))
    with through_door("webhook"):
        assert hook("websearch", "GET", "https://example.com/", "example.com") is None
        assert make_action_kernel(orch)(Action(kind="plugin.egress", payload={})).verdict is Verdict.DENY


def test_an_outside_door_stays_over_what_it_starts_and_a_decision_takes_it_off():
    with through_door("webhook"):
        for inner in ("job-turn", "api-owner", "mcp-owner", "widget"):
            with through_door(inner):
                assert current_unattended_door() == "webhook"
        with through_door(""):
            assert current_unattended_door() == ""
        assert current_unattended_door() == "webhook"
    with through_door("job-turn"), through_door("webhook"):
        assert current_unattended_door() == "webhook"
    assert current_unattended_door() == ""


async def test_what_the_owner_approved_runs_although_the_door_is_closed_since(hub):
    seen = []

    async def executor(task):
        if task.kind == "writeback.github.create_issue":
            seen.append(current_unattended_door())
            # a broker's own check while it carries the approved action out
            seen.append(authorize(Action(kind="plugin.egress", origin="job-script:one:1:hop:0"), policy=AutonomyPolicy(),
                                  unattended_policy=lambda: {"job-url-monitor": "deny"}).verdict)
        return {"status": "ok"}

    webhook_agent(hub)
    [card] = hub.cards()
    assert hub.policy({"webhook": "deny"}).status_code == 200
    hub.orch.autonomy.executor = executor
    try:
        with through_door("webhook"):         # the decision itself arrives through a door, over MCP for one
            reply = hub.client.post(f"/autonomy/tasks/{card['id']}/decision", json={"action": "accept"}, headers=ADMIN)
            assert reply.status_code == 200, reply.text
            hub.client.portal.call(hub.orch.autonomy.tick)
    finally:
        hub.orch.autonomy.executor = None
    assert seen == ["", Verdict.QUEUE] and hub.orch.autonomy_queue.get(card["id"]).status == "done"


# ── other agents and room members ────────────────────────────────────────────

def test_another_agents_task_waits_in_the_inbox_or_is_refused(hub, monkeypatch, tmp_path):
    from agents.core.a2a import A2ARegistry, _hmac
    from agents.core.routers import a2a as router

    monkeypatch.setenv("JARVIS_A2A_ENABLED", "1")
    registry = A2ARegistry(tmp_path / "a2a.json")
    monkeypatch.setattr(router, "_get_a2a_registry", lambda: registry)
    monkeypatch.setattr(router, "_reachable", lambda _request: True)
    secret = registry.add_peer("alice")["secret"]

    def send(text, key=secret):
        raw = json.dumps({"task": {"text": text}})
        return hub.client.post("/api/a2a/task", content=raw, headers={
            "x-a2a-peer": "alice", "x-signature-256": "sha256=" + _hmac(key, raw).removeprefix("sha256=")})

    assert send("one").json()["status"] == "pending"
    assert hub.policy({"a2a": "deny"}).status_code == 200
    refused = send("two")
    assert refused.status_code == 403 and refused.json() == {"error": "unattended_origin_denied"}
    assert send("three", key="wrong").status_code == 401           # a stranger learns nothing of the rule
    assert [row["status"] for row in registry.list_inbox()] == ["pending"]


async def test_a_room_members_call_is_queued_or_refused_by_the_hubs_own_intake(hub, tmp_path):
    from tests import test_h658_remote_members as rooms

    clock, apps = rooms.Clock(), {}
    transport = rooms.AsgiTransport(apps)
    target = rooms._hub(tmp_path, "t", rooms.HUB_T, clock, transport)
    member = rooms._hub(tmp_path, "m", rooms.HUB_M, clock, transport)
    apps[rooms.TARGET_URL] = target.app
    _out, link = await rooms._join(SimpleNamespace(t=target, m=member))
    target.svc._enqueue = hub.orch.autonomy.govern_enqueue
    asked = await member.svc.remote_call(link["id"], "room_write", {"text": "one"})
    assert asked["reason"] == "approval_required"
    queue = hub.orch.autonomy_queue
    assert queue.get(asked["task_id"]).status == "blocked"
    assert hub.policy({"room-peer": "deny"}).status_code == 200
    refused = await member.svc.remote_call(link["id"], "room_write", {"text": "two"})
    assert refused["status_code"] == 403 and refused["reason"] == "unattended_origin_denied"
    assert target.calls == []
    queue.transition(asked["task_id"], "rejected", decided_by="test", decision="clean")


# ── no door can be forgotten ─────────────────────────────────────────────────

#: Channels where a person writes or speaks, or that only pass on what another door started.
ATTENDED = OPERATOR_TURN_CHANNELS | INTERNAL_TURN_CHANNELS | {
    "telegram",                                    # a chat: the card reaches the owner there
    "hud",                                         # the owner's screen
    "autonomy", "subagent", "reflection", "compress",   # the hub's own model calls, inside other work
    "chrome",                                      # a browser build, not a turn's channel
}


def test_every_channel_a_turn_can_name_is_attended_or_has_a_door():
    named = {}
    for path in (ROOT / "agents").rglob("*.py"):
        if "vendor" in path.parts or "upstream" in path.parts:
            continue
        for channel in re.findall(r"""\bchannel=["']([a-z0-9_]+)["']""", path.read_text(encoding="utf-8")):
            named.setdefault(channel, path.name)
    unknown = {channel: where for channel, where in named.items()
               if channel not in ATTENDED and channel not in CHANNEL_DOORS}
    assert not unknown, f"add each to CHANNEL_DOORS (nobody is there) or to ATTENDED here: {unknown}"
    assert not ATTENDED & set(CHANNEL_DOORS) and set(CHANNEL_DOORS.values()) <= set(TURN_DOORS)


def test_every_entry_point_that_marks_its_caller_as_outside_names_a_door():
    """A new entry that binds the untrusted origin must say which door it is."""
    accounted = {
        "action_origin.py", "tool_profiles.py", "orchestrator.py",   # the classification itself and the chat channels
        "session_mirror.py",           # copies a turn between the owner's own chats
        "inspector.py",                # a dry read of what a posture is offered
        "capability_hub.py",           # the same dry read, in a task of its own that ends with it
        "toolset_discovery.py",        # the same dry read for GET /v1/toolsets and GET /v1/skills
        "jobs_conversation.py",        # labels the line a job writes into the owner's own chat; no turn runs
        "image_control.py",            # binds what the owner's session or the old image task already carries
        "memory_kg.py", "jobs_guard.py", "autonomy_coordinator.py", "code_requests.py", "hub_restart_apply.py", "recall_taint.py",
        # re-bind what the current turn or the approved task already carries
        "session_background.py",       # tells what another agent answered; asks for nothing (H246)
        "jobs.py",                     # binds the scheduler's own label (UNATTENDED_DOORS)
    }
    missing = []
    for path in (ROOT / "agents").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if "vendor" in path.parts or "bind_action_origin(" not in source or path.name in accounted:
            continue
        if "through_door(" not in source and "outside_session(" not in source:
            missing.append(str(path.relative_to(ROOT)))
    assert not missing, missing


def test_every_door_is_named_in_the_setting_and_in_the_guide():
    from agents.core import settings_db

    label = next(row["label"] for row in settings_db.DEFAULTS
                 if (row["category"], row["key"]) == ("security", "unattended_policy"))
    guide = (ROOT / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    for door in [*TURN_DOORS, *(found.name for _pattern, found in unattended.UNATTENDED_DOORS)]:
        assert door in label and f"`{door}`" in guide, door


def test_only_the_owner_changes_the_rule(hub):
    for headers in ({}, {"X-User-Token": "test-user-secret"}):
        reply = hub.client.put("/api/admin/settings/security", json={"values": {"unattended_policy": {"webhook": "deny"}}},
                               headers=headers)
        assert reply.status_code in (401, 403)
    assert hub.orch.get_setting(SETTING) == {}
