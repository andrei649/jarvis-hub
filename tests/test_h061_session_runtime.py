"""H061 — the hub bounds how many conversations run at once and lets idle ones go.

Every test drives the hub's own Orchestrator: messages through ``channel_handler``,
``POST /chat`` and the entry points that take no lease (``doors``: webhooks, rooms, MCP,
workflows, ...), housekeeping through the scheduler's ``session-sweep`` tick. Only the
agent is a stand-in: it records the prompt the hub built and how many run together.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core import resource_pressure, settings_db  # noqa: E402
from agents.core.commands import Principal  # noqa: E402
from agents.core.config import JarvisConfig  # noqa: E402
from agents.core.orchestrator import TURN_BUSY_REPLY, Orchestrator  # noqa: E402

CAP = "sessions.max_concurrent_sessions"
STALE = "sessions.stale_turn_seconds"


class Agent:
    """Answers with the last line it was asked, records its prompts, and counts how many
    of its calls run at the same time. ``hold`` keeps a call open until ``gate`` is set."""

    def __init__(self):
        self.id = self.name = "jarvis"
        self.config = {}
        self.has_heartbeat = False
        self.status = "idle"
        self.last_latency = 0.0
        self.prompts: list[tuple[str, str]] = []
        self.running = self.peak = 0
        self.gate = asyncio.Event()
        self.hold = "slow"
        self.inside = None

    def _record_failure(self, *_args):
        return None

    async def process(self, text, context=None, **_kwargs):
        # The request ends the prompt; "User: " stands before it only after a history (D44).
        asked = text.rsplit("User: ", 1)[-1].rsplit("\n\n", 1)[-1].strip()
        self.prompts.append((asked, text))
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            if self.inside is not None:
                await self.inside(asked, context)
            if asked.startswith(self.hold):
                await self.gate.wait()
            return f"answer to {asked}"
        finally:
            self.running -= 1

    def asked(self):
        return [name for name, _ in self.prompts]

    def prompt_for(self, asked):
        return next(text for name, text in reversed(self.prompts) if name == asked)


@pytest.fixture
def pressure(tmp_path, monkeypatch):
    """The hub's own pressure watch, fed the memory percent a test chooses."""
    reading = {"memory": 40.0}
    monitor = resource_pressure.PressureMonitor(
        tmp_path / "pressure.json", boot_id="boot",
        sampler=lambda: resource_pressure.Sample(memory=reading["memory"], disks={}))
    monkeypatch.setattr(resource_pressure, "_MONITOR", monitor)
    from agents.core import turn_runtime

    monkeypatch.setattr(turn_runtime, "PRESSURE_MAX_AGE_SECONDS", 0.0)     # every sweep reads again
    return reading


@pytest.fixture
async def hub(tmp_path, monkeypatch, pressure):
    from agents.core.memory import conversation, persistence

    for module in (persistence, conversation):
        monkeypatch.setattr(module, "MEMORY_DIR", tmp_path / "memory")
    orch = Orchestrator(JarvisConfig())
    orch._session_lifecycle_path = tmp_path / "routes.sqlite"
    orch.checkpoints.db_path = str(tmp_path / "checkpoints.db")
    orch.checkpoints.initialize()
    orch.load_runtime_settings()
    orch.session_id = await orch.memory.new_session("session_owner")
    chosen: dict = {}
    real = orch.get_setting
    orch.get_setting = lambda key, default=None: chosen[key] if key in chosen else real(key, default)
    orch.chosen = chosen
    orch.agents = {"jarvis": Agent()}
    orch._title_session = lambda text, channel: None
    yield orch
    orch.agents["jarvis"].gate.set()
    orch.checkpoints.close()


def say(orch, text, chat=1):
    return orch.channel_handler(text, channel="telegram", chat_id=chat, sender=f"u{chat}")


def session_of(orch, chat=1):
    from agents.core.channels.session import SessionSource, build_session_key

    return orch._channel_sessions[build_session_key(
        SessionSource(channel="telegram", sender=f"u{chat}", thread_id=chat, client_id=None, chat_type=None))]


async def until(predicate, timeout=3.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            pytest.fail("condition not reached in time")
        await asyncio.sleep(0.005)


async def sweep(orch):
    return await orch._scheduler.run_session_sweep_tick()


def loaded(orch):
    return orch.memory.conversation.sessions


# ── the cap ──────────────────────────────────────────────────────────────────────


async def test_a_burst_of_chats_never_runs_more_turns_than_the_cap_and_every_one_is_answered(hub):
    hub.chosen[CAP] = 2
    agent = hub.agents["jarvis"]
    turns = [asyncio.create_task(say(hub, f"slow {n}", chat=n)) for n in range(1, 6)]
    await until(lambda: agent.running >= 2)
    await asyncio.sleep(0.1)

    assert agent.running == 2 and len(agent.prompts) == 2
    assert hub.turn_slots() == {"running": 2, "per_session": 1, "cap": 2}
    assert len(hub.turn_holders()) == 2
    agent.gate.set()
    replies = await asyncio.gather(*turns)

    assert replies == [f"answer to slow {n}" for n in range(1, 6)]
    assert agent.peak == 2
    # First come, first served. Two turns run at once, so the two may reach the agent either way round.
    order = [int(prompt.split()[1]) for prompt in agent.asked()]
    assert sorted(order) == list(range(1, 6)) and all(abs(place - n) <= 1 for place, n in enumerate(order, 1)), order
    assert hub.turn_slots()["running"] == 0


async def test_a_hub_nobody_configured_is_bounded_too(hub):
    agent = hub.agents["jarvis"]
    cap = hub.turn_slots()["cap"]
    assert type(cap) is int and 1 <= cap <= 32
    turns = [asyncio.create_task(say(hub, f"slow {n}", chat=n)) for n in range(1, cap + 6)]
    await until(lambda: agent.running >= cap)
    await asyncio.sleep(0.1)
    assert agent.running == cap
    agent.gate.set()
    assert all(reply.startswith("answer to") for reply in await asyncio.gather(*turns))
    assert agent.peak == cap


@pytest.mark.parametrize("stored", [0, -3, True, "lots", 1.5, float("nan"), None, 10**9])
async def test_a_damaged_cap_is_never_read_as_unlimited(hub, stored):
    hub.chosen[CAP] = stored
    default = next(row["value"] for row in settings_db.DEFAULTS
                   if (row["category"], row["key"]) == ("sessions", "max_concurrent_sessions"))
    assert hub.turn_slots()["cap"] == default


async def test_a_message_that_waited_too_long_for_a_place_is_told_so_and_never_ran(hub):
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    first = asyncio.create_task(say(hub, "slow a", chat=1))
    await until(lambda: agent.running == 1)
    hub._turn_lease_max_wait = 0.05

    reply = await say(hub, "b", chat=2)

    assert "as many conversations as" in reply and reply != TURN_BUSY_REPLY
    assert await say(hub, "c", chat=1) == TURN_BUSY_REPLY           # its own chat is what is busy
    assert agent.asked() == ["slow a"]
    agent.gate.set()
    assert await first == "answer to slow a"
    assert await say(hub, "b", chat=2) == "answer to b"


async def test_the_web_chat_waits_for_a_place_as_a_channel_does(hub, monkeypatch):
    import httpx

    from agents import web

    monkeypatch.setattr(web, "orch", hub)
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    first = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)
    hub._turn_lease_max_wait = 0.05
    transport = httpx.ASGITransport(app=web.app, client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        posted = (await client.post("/chat", json={"message": "hello"})).json()
        streamed = (await client.post("/chat/stream", json={"message": "hello"})).text
        slots = (await client.get("/status")).json()["slots"]["turns"]
    end = next(row for row in (json.loads(line[6:]) for line in streamed.splitlines() if line.startswith("data: "))
               if row["type"] == "end")

    assert "as many conversations as" in posted["reply"]
    assert "as many conversations as" in end["text"]
    assert slots == {"running": 1, "per_session": 1, "cap": 1}
    assert agent.asked() == ["slow a"]
    agent.gate.set()
    await first


async def test_an_api_client_is_told_the_hub_is_full_not_that_its_conversation_is_busy(hub):
    from agents.core.openai_api.store import OpenAIApiStore
    from agents.core.openai_api.turn import TurnBusy, run_turn
    from agents.core.routers.openai_compat import _turn_error

    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    first = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)
    hub._turn_lease_max_wait = 0.05
    key = OpenAIApiStore(":memory:").issue("x")[1]
    with pytest.raises(TurnBusy) as refused:
        await run_turn(hub, key, "hi", session_id="oai-x", agent_override=None, known_session=False)
    error = _turn_error(refused.value)
    assert (error.status, error.code) == (429, "hub_busy")
    agent.gate.set()
    await first


async def test_someone_who_gives_up_waiting_does_not_keep_a_place(hub):
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    first = asyncio.create_task(say(hub, "slow a", chat=1))
    await until(lambda: agent.running == 1)
    gone = asyncio.create_task(say(hub, "slow b", chat=2))
    await asyncio.sleep(0.05)
    gone.cancel()
    await asyncio.gather(gone, return_exceptions=True)
    agent.gate.set()
    await first
    assert hub.turn_slots()["running"] == 0
    assert await say(hub, "again", chat=2) == "answer to again"      # its own lease is free as well


async def test_background_work_never_waits_in_line_for_a_place(hub):
    """An idle-only turn (a heartbeat, a background job) gives way at once."""
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    first = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)
    async with asyncio.timeout(1):
        async with hub.turn_lease("session_other", idle_only=True) as held:
            assert held is False
    agent.gate.set()
    await first


# ── every way in ─────────────────────────────────────────────────────────────────


@pytest.fixture
def doors(hub, monkeypatch, tmp_path):
    """The real entry points that hand the hub a message without a session's lease."""
    import httpx

    from agents import web
    from agents.core.arena import Arena
    from agents.core.notes import NotesStore
    from agents.core.observability.datasets import DatasetStore
    from agents.core.rooms import RoomStore
    from agents.core.routers import eval as eval_router
    from agents.core.routers import webhooks as webhooks_router
    from agents.core.webhooks import WebhookStore
    from agents.core.workflows.engine import WorkflowEngine
    from agents.core.workflows.pipeline import Pipeline, WorkflowStep

    monkeypatch.setattr(web, "orch", hub)
    hub.agents["friday"] = hub.agents["jarvis"]
    hub.rooms = RoomStore(path=tmp_path / "rooms.json")
    hub.arena = Arena(path=tmp_path / "arena.json")
    hub.notes = NotesStore(path=tmp_path / "notes.json")
    hub.workflow_engine = WorkflowEngine(hub)
    hooks = WebhookStore(path=tmp_path / "hooks.json")
    monkeypatch.setattr(webhooks_router, "_webhook_store", hooks)
    datasets = DatasetStore(root=tmp_path / "evals")
    monkeypatch.setattr(eval_router, "_dataset_store", datasets)
    datasets.save_version("d", [{"name": "c", "prompt": "slow eval", "expect_contains": "answer to"}])
    hub.workflow_registry.register(Pipeline(id="wide", name="wide", description="", steps=[
        WorkflowStep(id=f"s{n}", agent_id="jarvis", prompt_template=f"slow workflow {n}") for n in range(4)]))
    hook = hooks.create("jarvis")
    hub.notes.set(hub.session_id, "keep me")
    # A streamed turn talks to the model backend itself, past the stand-in agent.
    hub._handle_input_stream = lambda text, *_a: hub.agents["jarvis"].process(text)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app, client=("127.0.0.1", 1)),
                               base_url="http://localhost", timeout=30)

    async def mcp(text="slow mcp"):
        return await web._build_mcp_server().call_tool("ask_jarvis", {"text": text})

    def post(path, body, **headers):
        async def call():
            return await client.post(path, json=body, headers=headers)
        return call

    async def room():
        made = hub.rooms.create("r")
        return await client.post(f"/api/rooms/{made['id']}/message", json={"message": "slow room"})

    async def deliver(target, text, key):
        return await client.post(f"/api/webhooks/{target['id']}", json={"text": text},
                                 headers={"x-webhook-token": target["token"], "Idempotency-Key": key})

    return SimpleNamespace(
        hook=hook, hooks=hooks, deliver=deliver,
        webhook=post(f"/api/webhooks/{hook['id']}", {"text": "slow webhook"}, **{"x-webhook-token": hook["token"]}),
        room=room, mcp=mcp,
        workflow=post("/api/workflows/run", {"pipeline_id": "wide", "input": "x"}),
        crew=post("/api/workflows/hierarchical", {"goal": "g", "crew": [{"agent": "jarvis", "prompt": "slow crew"}] * 2}),
        builder=post("/api/workflows/step/generate", {"description": "slow builder"}),
        arena=post("/api/arena/run", {"query": "slow arena", "agents": ["jarvis", "friday"]}),
        notes=post("/api/notes/rewrite", {"instruction": "slow notes", "save": True}),
        eval=post("/api/eval/datasets/run", {"name": "d"}),
        widget=lambda: hub.handle_input("slow widget", channel="widget"),
        streamed=lambda: hub.handle_input_stream("slow streamed", channel="cli"),
    )


DOORS = ("webhook", "room", "mcp", "workflow", "crew", "builder", "arena", "notes", "eval", "widget", "streamed")


async def test_a_burst_through_any_door_never_runs_more_turns_than_the_cap(hub, doors):
    hub.chosen[CAP] = 2
    agent = hub.agents["jarvis"]
    agent.hold = ""                                                 # every call stays open until the gate opens
    seen = {}
    for name in DOORS:
        agent.gate.clear()
        agent.peak = 0
        burst = [asyncio.create_task(getattr(doors, name)()) for _ in range(5)]
        await until(lambda: agent.running >= 2)
        await asyncio.sleep(0.05)
        seen[name] = (agent.running, hub.turn_slots()["running"])
        agent.gate.set()
        replies = await asyncio.gather(*burst)
        seen[name] += (agent.peak,)
        assert all(getattr(reply, "status_code", 200) == 200 for reply in replies), name
        assert hub.turn_slots()["running"] == 0 and hub.turn_holders() == [], name
    assert seen == dict.fromkeys(DOORS, (2, 2, 2))


async def test_each_door_says_that_the_hub_was_full_and_never_takes_that_for_an_answer(hub, doors):
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    agent.hold = "slow a"
    first = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)
    hub._turn_lease_max_wait = 0.02

    refused = await doors.webhook()
    assert refused.status_code == 503 and int(refused.headers["retry-after"]) > 0
    assert doors.hooks.get(doors.hook["id"])["last_delivery"]["ok"] is False
    assert "as many conversations as" in (await doors.room()).json()["reply"]
    tool = await doors.mcp()
    assert tool["isError"] is True and "as many conversations as" in tool["content"][0]["text"]
    ran = (await doors.workflow()).json()
    assert ran["ok"] is False and ran["result"]["s0"].startswith("[error:")
    crew = (await doors.crew()).json()
    assert crew["ok"] is False and "as many conversations as" in crew["final"]
    assert [member["attempts"] for member in crew["members"]] == [1]   # it waited for a place once, not per try
    assert (await doors.notes()).status_code == 503
    assert hub.notes.get(hub.session_id) == "keep me"
    assert (await doors.eval()).json()["passed"] == 0
    assert agent.asked() == ["slow a"]                              # none of them ran
    agent.gate.set()
    await first


def _pipelines():
    """One workflow of each shape that reaches the hub's agents."""
    from agents.core.workflows.pipeline import Pipeline, WorkflowStep

    def ask(sid, prompt, **kw):
        return WorkflowStep(id=sid, agent_id="jarvis", prompt_template=prompt, **kw)

    shapes = {
        "chain": [ask("a", "first: {_input}"), ask("b", "second", depends_on=["a"]),
                  ask("c", "third", depends_on=["b"])],
        "side": [ask("a", "first: {_input}"), ask("b", "second")],
        "tidy": [WorkflowStep(id="t", agent_id="", prompt_template="{_input}", kind="transform",
                              transform={"op": "formatter", "mode": "strip"}),
                 ask("a", "first: {_input}", depends_on=["t"])],
        "routed": [ask("a", "first: {_input}", kind="router", router={"routes": {"x": "friday"}, "default": "friday"})],
        "judged": [ask("a", "first: {_input}", kind="critic", critic={"target": "a", "max_retries": 3})],
        "looped": [WorkflowStep(id="l", agent_id="", prompt_template="", kind="loop",
                                loop={"steps": [ask("a", "first: {_input}").to_dict()], "max_iterations": 5})],
        "nested": [WorkflowStep(id="n", agent_id="", prompt_template="{_input}", kind="subflow",
                                subflow={"steps": [ask("a", "first: {_input}").to_dict()]})],
    }
    return [Pipeline(id=name, name=name, description="", steps=steps) for name, steps in shapes.items()]


async def test_a_workflow_a_full_hub_never_started_is_sent_again_and_then_runs(hub, doors):
    """Whatever the workflow's shape: 503, the same key stays usable, and the hub's wait for a
    place is spent once, not once per step."""
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    hub._turn_lease_max_wait = 0.02
    for pipeline in _pipelines():
        hub.workflow_registry.register(pipeline)
        hook = doors.hooks.create(pipeline.id, target_type="workflow")
        agent.gate.clear()
        agent.prompts.clear()
        first = asyncio.create_task(say(hub, "slow a"))
        await until(lambda: agent.running == 1)

        refused = await doors.deliver(hook, "evt", key="k1")
        assert refused.status_code == 503 and int(refused.headers["retry-after"]) > 0, pipeline.id
        assert refused.json()["ok"] is False
        assert doors.hooks.get(hook["id"])["last_delivery"]["ok"] is False
        assert agent.asked() == ["slow a"], pipeline.id
        assert len(hub.workflow_engine.recent(1)[0]["steps"]) <= 2, pipeline.id

        agent.gate.set()
        await first
        again = await doors.deliver(hook, "evt", key="k1")
        assert again.status_code == 200 and "replayed" not in again.json(), pipeline.id
        assert "first: evt" in agent.asked(), pipeline.id


async def test_a_workflow_the_hub_had_no_room_to_finish_stops_and_is_not_repeated(hub, doors):
    """Its first step ran, so a blind retry would do that step twice; and the refusal is
    never handed to a later step as if it were an answer."""
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    hub.workflow_registry.register(_pipelines()[0])
    hook = doors.hooks.create("chain", target_type="workflow")
    others = []

    async def inside(asked, _context):
        if asked == "first: evt":
            others.append(asyncio.create_task(say(hub, "slow other", chat=2), context=contextvars.Context()))
            await until(lambda: hub._turn_gate._waiting)
            hub._turn_lease_max_wait = 0.02                             # from here on: the second step's wait

    agent.inside = inside
    got = await doors.deliver(hook, "evt", key="k1")

    body = got.json()
    assert got.status_code == 200 and body["ok"] is False
    assert body["steps"] == ["a", "b"] and body["delivery"]["ok"] is False
    assert "no free place at b" in body["delivery"]["reason"]
    assert doors.hooks.get(hook["id"])["last_delivery"]["reason"] == body["delivery"]["reason"]
    agent.gate.set()
    await asyncio.gather(*others)
    assert (await doors.deliver(hook, "evt", key="k1")).json()["replayed"] is True
    assert agent.asked() == ["first: evt", "slow other"]                # not again, and never the third


async def test_a_queued_workflow_a_full_hub_never_started_keeps_all_its_attempts(hub, doors, tmp_path):
    from agents.core.workflows.pending_queue import WorkflowPendingQueue

    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    hub._turn_lease_max_wait = 0.02
    hub.workflow_registry.register(_pipelines()[0])
    queue = WorkflowPendingQueue(path=tmp_path / "pending.json")
    for name in ("one", "two"):
        queue.enqueue("chain", name, now=1.0, max_attempts=1)
    first = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)

    summary = await hub.workflow_engine.drain_pending(queue, hub.workflow_registry.get, now=2.0)
    assert summary == {"ran": 0, "done": 0, "retried": 0, "dead": 0, "skipped": 1}     # and it asked once
    assert [(row["status"], row["attempts"]) for row in queue.list()] == [("pending", 0)] * 2
    agent.gate.set()
    await first
    summary = await hub.workflow_engine.drain_pending(queue, hub.workflow_registry.get, now=2.0)
    assert summary["done"] == 2 and "first: one" in agent.asked() and "first: two" in agent.asked()


async def test_the_steps_of_a_turn_share_its_place(hub):
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    asked = []

    async def inside(text, _context):
        if text == "outer":
            asked.extend(await asyncio.gather(*(hub.handle_input(f"step {n}", channel="workflow") for n in range(3))))

    agent.inside = inside
    async with asyncio.timeout(5):
        assert await say(hub, "outer") == "answer to outer"
    assert asked == [f"answer to step {n}" for n in range(3)]
    assert hub.turn_slots()["running"] == 0


async def test_work_a_turn_left_running_keeps_the_place_it_runs_in(hub):
    """Otherwise a turn that starts another and ends frees a place that is still in use."""
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    tasks = []

    async def inside(text, _context):
        if text == "outer":
            tasks.append(asyncio.create_task(hub.handle_input("slow left behind", channel="internal")))
            await until(lambda: "slow left behind" in agent.asked())

    agent.inside = inside
    assert await say(hub, "outer") == "answer to outer"
    assert hub.turn_slots()["running"] == 1
    next_one = asyncio.create_task(say(hub, "next", chat=2))
    await asyncio.sleep(0.05)
    assert "next" not in agent.asked()
    agent.gate.set()
    assert await next_one == "answer to next" and await tasks[0] == "answer to slow left behind"
    assert hub.turn_slots()["running"] == 0


async def test_a_stalled_turn_without_a_lease_is_ended_too(hub, doors, monkeypatch):
    from agents.core import turn_runtime

    hub.chosen[CAP] = 1
    hub.chosen[STALE] = 60
    for key in ("agents.agent_timeout_seconds", "agents.reasoning_timeout_seconds"):
        hub.chosen[key] = 5
    agent = hub.agents["jarvis"]
    for name in ("webhook", "mcp", "workflow"):
        stuck = asyncio.create_task(getattr(doors, name)())
        await until(lambda: agent.running == 1)
        with monkeypatch.context() as clock:
            real = turn_runtime.monotonic
            clock.setattr(turn_runtime, "monotonic", lambda real=real: real() + 3600)
            assert (await sweep(hub))["stalled"] == 1
        if name == "workflow":                     # its other steps still run; only the stalled one is lost
            agent.gate.set()
        ended = await asyncio.wait_for(stuck, 2)
        said = json.dumps(ended) if name == "mcp" else ended.text
        assert "no progress" in said, name
        if name == "mcp":
            assert ended["isError"] is True
        assert hub.turn_slots()["running"] == 0 and agent.running == 0
        agent.prompts.clear()


async def test_a_webhook_turn_the_hub_ended_is_a_failure_and_its_retry_does_not_run_it_again(hub, doors, monkeypatch):
    from agents.core import turn_runtime

    hub.chosen[STALE] = 60
    for key in ("agents.agent_timeout_seconds", "agents.reasoning_timeout_seconds"):
        hub.chosen[key] = 5
    agent = hub.agents["jarvis"]
    stuck = asyncio.create_task(doors.deliver(doors.hook, "slow evt", "k-1"))
    await until(lambda: agent.running == 1)
    with monkeypatch.context() as clock:
        real = turn_runtime.monotonic
        clock.setattr(turn_runtime, "monotonic", lambda: real() + 3600)
        assert (await sweep(hub))["stalled"] == 1
    first = (await asyncio.wait_for(stuck, 2)).json()
    assert first["ok"] is False and "no progress" in first["response"] and first["delivery"]["ok"] is False
    again = (await doors.deliver(doors.hook, "slow evt", "k-1")).json()
    assert again["ok"] is False and again["replayed"] is True
    assert agent.asked() == ["slow evt"]                # what it had started can still finish


# ── the owner and a full hub ─────────────────────────────────────────────────────


@pytest.fixture
def owner(hub, monkeypatch):
    """Every chat is the owner's."""
    monkeypatch.setattr(hub, "_channel_principal", lambda channel, sender, chat, scope=None: Principal(
        channel=channel, sender=sender, admin=True, chat=str(chat)))


async def test_the_owner_can_inspect_and_stop_a_full_hub_from_another_chat(hub, owner, monkeypatch):
    import httpx

    from agents import web
    from agents.core import estop

    monkeypatch.setattr(web, "orch", hub)
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    first = asyncio.create_task(say(hub, "slow a", chat=1))
    await until(lambda: agent.running == 1)
    hub._turn_lease_max_wait = 0.05
    engaged = []
    monkeypatch.setattr(estop, "engage", lambda *a, **k: engaged.append(a) or {"reason": "x"})

    for command in ("/status", "/help", "/nerva status", "/stop", "/approvals"):
        reply = await say(hub, command, chat=2)
        assert "as many conversations as" not in reply, command
    assert engaged
    transport = httpx.ASGITransport(app=web.app, client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        posted = (await client.post("/chat", json={"message": "/status"})).json()
        streamed = (await client.post("/chat/stream", json={"message": "/status"})).text
    assert "as many conversations as" not in posted["reply"] + streamed
    assert hub.turn_slots() == {"running": 1, "per_session": 1, "cap": 1}

    # Anything that goes to the model still waits, however it is spelled.
    for text in ("hello", "/plan tidy up", "/bundle x", "/statusx", "status"):
        assert "as many conversations as" in await say(hub, text, chat=2), text
    assert agent.asked() == ["slow a"]
    agent.gate.set()
    await first


async def test_work_a_control_command_starts_does_not_inherit_its_exemption(hub, owner):
    from agents.core.commands import SlashCommand

    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    tasks = []

    async def status(_ctx):
        tasks.append(asyncio.create_task(hub.handle_input("slow started", channel="internal")))
        await asyncio.sleep(0.05)
        return "started"

    hub.commands.unregister(hub.commands.get("status"))
    hub.commands.register(SlashCommand("status", "s", status))
    first = asyncio.create_task(say(hub, "slow a", chat=1))
    await until(lambda: agent.running == 1)
    async with asyncio.timeout(2):
        assert await say(hub, "/status", chat=2) == "started"
    assert agent.running == 1 and len(tasks) == 1
    agent.gate.set()
    await asyncio.gather(first, *tasks)
    assert agent.peak == 1


def test_every_control_command_is_one_the_hub_has():
    from agents.core.commands import CONTROL_COMMANDS, build_default_registry

    registry = build_default_registry()
    assert {name for name in CONTROL_COMMANDS if registry.get(name) is None} == set()


async def test_side_questions_are_answered_beside_a_full_hub_and_are_bounded_too(hub, owner):
    from agents.core.commands import SlashCommand
    from agents.core.turn_runtime import SIDE_QUESTION_PLACES

    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    asked, gate = [], asyncio.Event()

    async def btw(ctx):
        asked.append(ctx.args)
        await gate.wait()
        return "beside"

    hub.commands.unregister(hub.commands.get("btw"))
    hub.commands.register(SlashCommand("btw", "s", btw))
    first = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)
    side = [asyncio.create_task(say(hub, f"/btw {n}")) for n in range(5)]
    await until(lambda: len(asked) >= SIDE_QUESTION_PLACES)
    await asyncio.sleep(0.05)
    assert len(asked) == SIDE_QUESTION_PLACES
    assert hub.turn_slots()["running"] == 1 and len(hub.turn_holders()) == 1
    gate.set()
    assert await asyncio.gather(*side) == ["beside"] * 5
    agent.gate.set()
    await first


async def test_the_answer_a_turn_waits_for_needs_no_place_even_under_the_owners_own_name(hub, owner, monkeypatch):
    """/approve, /deny and /agents are answered on a full hub whose /btw places are taken too."""
    from agents.core import turn_runtime
    from agents.core.commands import SlashCommand

    monkeypatch.setattr(turn_runtime, "SIDE_QUESTION_PLACES", 0)
    settings_db.put_category("commands", {"quick_commands": {"ok": {"type": "alias", "target": "/approve"}}})
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]

    async def answered(ctx):
        return "answered"

    for name in ("approve", "deny", "agents"):
        hub.commands.unregister(hub.commands.get(name))
        hub.commands.register(SlashCommand(name, "s", answered))
    first = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)
    hub._turn_lease_max_wait = 0.05
    try:
        for command in ("/approve 1", "/deny 1", "/agents", "/ok 1"):
            assert await say(hub, command) == "answered", command
        assert "as many conversations as" in await say(hub, "/btw why")
    finally:
        settings_db.put_category("commands", {"quick_commands": {}})
    agent.gate.set()
    await first


# ── a turn that stopped moving ───────────────────────────────────────────────────


async def test_a_turn_with_no_progress_is_ended_and_its_chat_goes_on(hub, monkeypatch):
    """The chat of a wedged turn is not lost until the hub restarts: the sweep ends the
    turn, tells its sender, and the message waiting behind it is answered."""
    hub.chosen[CAP] = 1
    hub.chosen[STALE] = 60
    for key in ("agents.agent_timeout_seconds", "agents.reasoning_timeout_seconds"):
        hub.chosen[key] = 5
    agent = hub.agents["jarvis"]
    first = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)
    waiting = asyncio.create_task(say(hub, "b"))
    await asyncio.sleep(0.02)

    assert (await sweep(hub))["stalled"] == 0                         # it only just started
    from agents.core import turn_runtime

    real = turn_runtime.monotonic
    monkeypatch.setattr(turn_runtime, "monotonic", lambda: real() + 3600)
    assert (await sweep(hub))["stalled"] == 1

    reply = await asyncio.wait_for(first, 2)
    assert "no progress" in reply and "may still finish" in reply
    assert await asyncio.wait_for(waiting, 2) == "answer to b"
    assert hub.turn_slots()["running"] == 0 and agent.running == 0


async def test_a_retry_the_hub_ended_still_says_that_the_chat_moved(hub, owner, monkeypatch):
    from agents.core import turn_runtime

    agent = hub.agents["jarvis"]
    agent.gate.set()
    await say(hub, "slow a")
    before = session_of(hub)
    agent.gate.clear()
    retried = asyncio.create_task(say(hub, "/retry"))
    await until(lambda: agent.running == 1)
    real = turn_runtime.monotonic
    monkeypatch.setattr(turn_runtime, "monotonic", lambda: real() + 10**6)
    assert (await sweep(hub))["stalled"] == 1

    reply = await asyncio.wait_for(retried, 2)
    moved = session_of(hub)
    assert "no progress" in reply and "Sent your last message again" in reply
    assert moved != before and f"Session: {moved}." in reply


async def test_a_turn_that_keeps_working_is_left_alone(hub, monkeypatch):
    from agents.core import turn_runtime
    from agents.core.channels.session_lifecycle import note_session_activity

    hub.chosen[STALE] = 60
    for key in ("agents.agent_timeout_seconds", "agents.reasoning_timeout_seconds"):
        hub.chosen[key] = 5
    now = {"t": 1000.0}
    monkeypatch.setattr(turn_runtime, "monotonic", lambda: now["t"])
    agent = hub.agents["jarvis"]
    beat = asyncio.Event()

    async def inside(_asked, _context):
        while not agent.gate.is_set():
            await beat.wait()
            beat.clear()
            note_session_activity()                                    # what a token or a tool event does

    agent.inside = inside
    turn = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)
    for _ in range(4):
        now["t"] += 50
        beat.set()
        await asyncio.sleep(0.01)
        assert (await sweep(hub))["stalled"] == 0
    agent.gate.set()
    beat.set()
    assert await turn == "answer to slow a"


async def test_a_late_step_of_an_ended_turn_cannot_write_or_act(hub, monkeypatch):
    """What an ended turn left behind (a callback, a task it started) no longer owns the
    conversation: its text is not stored and its tool call is refused."""
    from agents.core import turn_runtime
    from agents.core.tool_rpc import ToolRPCServer

    hub.chosen[STALE] = 60
    for key in ("agents.agent_timeout_seconds", "agents.reasoning_timeout_seconds"):
        hub.chosen[key] = 5
    ran = []
    tools = ToolRPCServer()
    tools.register_tool("probe", lambda args: ran.append(1) or {"ok": True})
    agent = hub.agents["jarvis"]
    wake, late = asyncio.Event(), []

    async def callback(sid):
        await wake.wait()
        late.append((await tools.handle({"tool": "probe", "args": {}}))["reason"])
        try:
            await hub.memory.add_turn(sid, "assistant", "late answer", agent_id="jarvis")
        except turn_runtime.TurnAbandoned:
            late.append("not stored")

    tasks = []

    async def inside(asked, context):
        if asked.startswith("slow"):
            tasks.append(asyncio.create_task(callback(context["session_id"])))

    agent.inside = inside
    first = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)
    real = turn_runtime.monotonic
    monkeypatch.setattr(turn_runtime, "monotonic", lambda: real() + 3600)
    await sweep(hub)
    await first
    assert await say(hub, "b") == "answer to b"
    wake.set()
    await asyncio.gather(*tasks)

    assert late == ["turn_abandoned", "not stored"] and ran == []
    texts = [row["content"] for row in await hub.memory.get_history(session_of(hub))]
    assert "late answer" not in texts and texts[-1] == "answer to b"


async def test_what_a_cancelled_turn_left_running_cannot_write_to_its_chat_afterwards(hub):
    from agents.core import turn_runtime

    agent = hub.agents["jarvis"]
    wake, tasks = asyncio.Event(), []

    async def callback(sid):
        await wake.wait()
        await hub.memory.add_turn("another_session", "user", "elsewhere")   # not that chat's business
        with pytest.raises(turn_runtime.TurnAbandoned):
            await hub.memory.add_turn(sid, "assistant", "late answer", agent_id="jarvis")

    async def inside(asked, context):
        if asked.startswith("slow"):
            tasks.append(asyncio.create_task(callback(context["session_id"])))

    agent.inside = inside
    turn = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    assert turn.cancelled() and hub.turn_slots()["running"] == 0
    assert await say(hub, "b") == "answer to b"
    wake.set()
    await asyncio.gather(*tasks)
    assert "late answer" not in [row["content"] for row in await hub.memory.get_history(session_of(hub))]


@pytest.fixture
async def scheduler(hub):
    """The hub's own scheduler, started as at boot but without the hub's jobs."""
    from agents.core.heartbeat import HeartbeatScheduler

    beats = HeartbeatScheduler()
    beats.start(None)
    yield beats.scheduler
    beats.stop()


@pytest.mark.parametrize("ending", ["stalled", "cancelled"])
async def test_a_job_does_not_belong_to_the_ended_turn_that_last_woke_the_scheduler(
        hub, scheduler, monkeypatch, ending):
    """The scheduler re-arms its timer in the context of whoever last touched it, so every
    job after that ran as part of that turn: its tools refused, its message not stored."""
    from agents.core import turn_runtime
    from agents.core.tool_rpc import ToolRPCServer

    hub.chosen[STALE] = 60
    for key in ("agents.agent_timeout_seconds", "agents.reasoning_timeout_seconds"):
        hub.chosen[key] = 5
    tools = ToolRPCServer()
    tools.register_tool("probe", lambda args: {"ok": True})
    agent = hub.agents["jarvis"]
    chat, runs = [], []

    async def job():
        if chat:
            called = await tools.handle({"tool": "probe", "args": {}})
            try:
                await hub.memory.add_turn(chat[0], "assistant", "your digest", agent_id="jarvis")
                runs.append((called.get("reason"), "stored"))
            except turn_runtime.TurnAbandoned:
                runs.append((called.get("reason"), "not stored"))

    scheduler.add_job(job, "interval", seconds=0.02, max_instances=5)

    async def inside(asked, context):
        if asked.startswith("slow"):
            scheduler.add_job(job, "interval", seconds=3600)
            await asyncio.sleep(0.03)                                 # the wake-up has run
            chat.append(context["session_id"])

    agent.inside = inside
    turn = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: chat)
    if ending == "stalled":
        real = turn_runtime.monotonic
        monkeypatch.setattr(turn_runtime, "monotonic", lambda: real() + 3600)
        assert (await sweep(hub))["stalled"] == 1
    else:
        turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    runs.clear()
    await until(lambda: len(runs) >= 3)
    assert set(runs) == {(None, "stored")}


async def test_a_job_that_fires_while_the_turn_that_armed_it_runs_needs_its_own_place(hub, scheduler):
    """Else a job's turns run in that turn's place, past the cap, and keep the turn open."""
    hub.chosen[CAP] = 1
    agent = hub.agents["jarvis"]
    replies = []

    async def job():
        replies.append(await hub.handle_input("job", channel="internal"))

    async def inside(asked, _context):
        if asked.startswith("slow"):
            hub._turn_lease_max_wait = 0.02
            scheduler.add_job(job, "date")

    agent.inside = inside
    turn = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: replies)
    assert "as many conversations as" in replies[0] and agent.asked() == ["slow a"]
    agent.gate.set()
    assert await turn == "answer to slow a"


async def test_a_task_that_outlives_its_turn_takes_its_own_lease(hub):
    """It used to inherit the ended turn's lease and run beside the next turn."""
    hub._turn_lease_max_wait = 0.02
    release, seen = asyncio.Event(), []

    async def straggler():
        await release.wait()
        async with hub.turn_lease("k") as held:
            seen.append(held)

    async with hub.turn_lease("k") as held:
        assert held
        task = asyncio.create_task(straggler())

    async def next_turn():
        async with hub.turn_lease("k") as held:
            assert held
            release.set()
            await task

    await asyncio.create_task(next_turn(), context=contextvars.Context())
    assert seen == [False]
    assert hub.turn_slots()["running"] == 0


async def test_the_owner_can_switch_the_stall_watch_off(hub, monkeypatch):
    from agents.core import turn_runtime

    hub.chosen[STALE] = 0
    agent = hub.agents["jarvis"]
    turn = asyncio.create_task(say(hub, "slow a"))
    await until(lambda: agent.running == 1)
    real = turn_runtime.monotonic
    monkeypatch.setattr(turn_runtime, "monotonic", lambda: real() + 10**6)
    assert (await sweep(hub))["stalled"] == 0
    agent.gate.set()
    assert await turn == "answer to slow a"


# ── memory pressure ──────────────────────────────────────────────────────────────


async def test_under_memory_pressure_idle_conversations_leave_memory_and_come_back_whole(hub, pressure):
    agent = hub.agents["jarvis"]
    for chat in (1, 2):
        for n in range(3):
            await say(hub, f"message {n}", chat=chat)
    one, two = session_of(hub, 1), session_of(hub, 2)
    await say(hub, "hello", chat=9)                                   # the chat used last stays
    before = await hub.memory.get_history(one)
    stats = await hub.memory.get_session_stats()

    assert (await sweep(hub))["evicted"] == 0 and {one, two} <= set(loaded(hub))   # memory is fine
    pressure["memory"] = 97.0
    assert (await sweep(hub))["evicted"] == 2
    assert one not in loaded(hub) and two not in loaded(hub)
    after = await hub.memory.get_session_stats()
    assert (after["sessions"], after["total_turns"]) == (stats["sessions"], stats["total_turns"])

    await say(hub, "message 3", chat=1)
    restored = agent.prompt_for("message 3")
    assert "answer to message 2" in restored and "message 0" in restored
    assert two not in loaded(hub)                                     # only the one that was used
    await say(hub, "message 3", chat=2)
    assert (await hub.memory.get_history(one))[:6] == before
    assert {one, two} <= set(loaded(hub))
    # Byte for byte the prompt a conversation that never left memory gets (the warm prefix).
    pressure["memory"] = 40.0
    for n in range(4):
        await say(hub, f"message {n}", chat=3)
    assert agent.prompt_for("message 3") == restored


async def test_a_conversation_that_left_memory_and_came_back_is_the_same_one_to_an_open_image_review(hub, pressure):
    from agents.core.llm.vision_turn import history_fingerprint

    await say(hub, "hello", chat=1)
    await say(hub, "hello", chat=2)
    sid = session_of(hub, 1)
    reviewed = history_fingerprint(hub, sid)
    pressure["memory"] = 97.0
    assert (await sweep(hub))["evicted"] == 1 and sid not in loaded(hub)
    async with hub.turn_lease(sid) as held:                          # what the send takes first
        assert held and history_fingerprint(hub, sid) == reviewed
    await say(hub, "and then", chat=1)
    assert history_fingerprint(hub, sid) != reviewed


async def test_eviction_never_takes_a_running_turn_or_the_chat_on_screen(hub, pressure):
    agent = hub.agents["jarvis"]
    await say(hub, "hello", chat=1)
    await hub.handle_input("hello", channel="web")
    turn = asyncio.create_task(say(hub, "slow a", chat=1))
    await until(lambda: agent.running == 1)
    pressure["memory"] = 97.0

    assert (await sweep(hub))["evicted"] == 0
    assert {session_of(hub, 1), "session_owner"} <= set(loaded(hub))
    agent.gate.set()
    await turn


async def test_elevated_memory_lets_go_of_the_long_idle_only(hub, pressure):
    for chat in (1, 2):
        await say(hub, "hello", chat=chat)
    hub.memory.conversation.last_used[session_of(hub, 1)] -= 3600
    pressure["memory"] = 90.0

    assert (await sweep(hub))["evicted"] == 1
    assert session_of(hub, 1) not in loaded(hub) and session_of(hub, 2) in loaded(hub)


async def test_a_conversation_that_is_not_safely_on_disk_is_kept(hub, pressure):
    await say(hub, "hello", chat=1)
    await say(hub, "hello", chat=2)
    sid = session_of(hub, 1)
    from agents.core.memory import persistence

    path = persistence.memory_dir() / f"{sid}.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["turns"].pop()                                            # the last save never landed
    path.write_text(json.dumps(document), encoding="utf-8")
    pressure["memory"] = 97.0
    assert (await sweep(hub))["evicted"] == 0
    assert [t.content for t in loaded(hub)[sid]][-1] == "answer to hello"


async def test_a_history_that_cannot_be_read_back_is_refused_never_replaced(hub, pressure):
    await say(hub, "hello", chat=1)
    await say(hub, "hello", chat=2)
    sid = session_of(hub, 1)
    pressure["memory"] = 97.0
    assert (await sweep(hub))["evicted"] == 1
    from agents.core.memory import persistence

    path = persistence.memory_dir() / f"{sid}.json"
    path.write_text("{ damaged", encoding="utf-8")

    reply = await say(hub, "again", chat=1)
    assert not reply.startswith("answer to")
    assert path.read_text(encoding="utf-8") == "{ damaged"


async def test_a_deleted_conversation_does_not_come_back_from_eviction(hub, pressure):
    await say(hub, "hello", chat=1)
    await say(hub, "hello", chat=2)
    sid = session_of(hub, 1)
    pressure["memory"] = 97.0
    await sweep(hub)
    assert sid not in loaded(hub)
    await hub.memory.clear(sid)
    assert await hub.memory.get_history(sid) == []


async def test_an_ordinary_day_keeps_only_a_bounded_number_of_warm_conversations(hub, monkeypatch):
    from agents.core import turn_runtime

    monkeypatch.setattr(turn_runtime, "WARM_SESSION_LIMIT", 4)
    for chat in range(1, 6):
        await say(hub, "hello", chat=chat)
    await sweep(hub)
    warm = [chat for chat in range(1, 6) if session_of(hub, chat) in loaded(hub)]
    assert warm == [3, 4, 5]                                          # the longest unused leave first; the owner's own always stays


async def test_a_chat_whose_route_was_ended_elsewhere_starts_afresh(hub):
    """The durable row was retired (another process, an index clean-up) while this hub
    still held the chat's session in memory."""
    from agents.core.channels.session_reset import SessionResetStore

    await say(hub, "hello", chat=1)
    await say(hub, "hello", chat=2)
    old = session_of(hub, 1)
    base = next(iter(hub._channel_sessions))
    SessionResetStore(hub._session_lifecycle_path).retire(base)

    assert (await sweep(hub))["reaped"] == 1
    assert base not in hub._channel_sessions and old not in loaded(hub)
    await say(hub, "new start", chat=1)
    assert session_of(hub, 1) != old
    assert "hello" not in hub.agents["jarvis"].prompt_for("new start")


def test_a_container_near_its_own_limit_counts_as_memory_pressure(tmp_path):
    """The host can have room while the hub's cgroup is about to be killed; reclaimable
    page cache is not pressure."""
    (tmp_path / "memory.max").write_text("1000\n", encoding="ascii")
    (tmp_path / "memory.current").write_text("980\n", encoding="ascii")
    (tmp_path / "memory.stat").write_text("anon 5\ninactive_file 10\n", encoding="ascii")
    assert resource_pressure.cgroup_memory_percent(tmp_path) == pytest.approx(97.0)
    (tmp_path / "memory.max").write_text("max\n", encoding="ascii")
    assert resource_pressure.cgroup_memory_percent(tmp_path) is None
    v1 = tmp_path / "v1" / "memory"
    v1.mkdir(parents=True)
    (v1 / "memory.limit_in_bytes").write_text("1000", encoding="ascii")
    (v1 / "memory.usage_in_bytes").write_text("900", encoding="ascii")
    (v1 / "memory.stat").write_text("total_inactive_file 100\n", encoding="ascii")
    assert resource_pressure.cgroup_memory_percent(tmp_path / "v1") == pytest.approx(80.0)
    (v1 / "memory.limit_in_bytes").write_text(str(2**63 - 4096), encoding="ascii")
    assert resource_pressure.cgroup_memory_percent(tmp_path / "v1") is None
    assert resource_pressure.cgroup_memory_percent(tmp_path / "absent") is None


# ── wiring ───────────────────────────────────────────────────────────────────────


async def test_the_hub_schedules_the_sweep(hub, monkeypatch):
    jobs = {}
    hub.heartbeat_scheduler.scheduler = SimpleNamespace(
        add_job=lambda fn, *a, **kw: jobs.__setitem__(kw["id"], (fn, a, kw)))
    monkeypatch.delenv("JARVIS_TESTING", raising=False)
    hub._scheduler.schedule_session_sweep()
    fn, args, kw = jobs["session-sweep"]
    assert args == ("interval",) and kw["seconds"] <= 60
    assert set(await fn()) >= {"stalled", "reaped", "evicted"}
    assert "schedule_session_sweep" in type(hub._scheduler).schedule_all.__code__.co_names


@pytest.mark.parametrize("key,good,bad", [
    ("max_concurrent_sessions", [1, 12, 256], [0, 257, -1, 2.5, True, "4"]),
    ("stale_turn_seconds", [0, 60, 1800, 86400], [59, -1, 86401, True, "60", float("nan")]),
])
def test_the_owner_sets_both_bounds_within_reason(key, good, bad):
    for value in good:
        assert not settings_db.validate_category("sessions", {key: value})
    for value in bad:
        assert settings_db.validate_category("sessions", {key: value})
