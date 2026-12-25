"""H676 — a surface with nobody to answer is queued or refused, never granted.

Audit check (docs/research/2026-12-08-hermes-audit.csv, H676): "Define queue or deny per
unattended origin. Prove a missing operator never grants permission."

An unattended origin is a door a permission request can come through while no owner is
there to answer it. Nerva keeps a durable Decision Inbox, so each door ends in one of two
dispositions:

* ``queue`` — one blocked, ask-tier task in the inbox. No worker tick runs it; only a
  decision can move it.
* ``deny`` — refused on the spot: nothing is queued and nothing runs.

The scheduler's origin labels have one definition, ``agents/core/kernel/unattended.py``,
which the Action Kernel and the governed intake both read (the first section below):

==============================================================  ===========
Origin label                                                     Disposition
==============================================================  ===========
job ``task`` action (``inbound:job:<id>``)                       queue
scheduled script (``job-script:<id>:<run>``)                     queue
URL monitor request (``job-script:<id>:<run>:hop:<n>``)          queue
any other label with one of those two prefixes                   deny
==============================================================  ===========

A ``queue`` door is never granted on the risk policy alone, whatever its kind, the
autonomy mode or the level its producer asks for; an approval the owner recorded for the
exact task (a sealed receipt) still runs it.

The rest of the file pins what each door does end to end, including the conditions under
which a producer refuses before the table is reached and the model turns that tool
profiles govern:

==============================================================  ===========
Unattended door                                                  Disposition
==============================================================  ===========
job ``task`` action                                              queue
scheduled script, governed local terminal enabled                queue
scheduled script, governed local terminal not enabled            deny
URL monitor hop, enforced mediation not configured               deny
scheduled job's model turn, ``llm.internal_actuation`` off       deny
scheduled job's model turn, ``llm.internal_actuation`` on        queue
webhook delivery turn, script-wake turn (whatever the settings)  deny
==============================================================  ===========

The governed path is real in every row: job runner, coordinator intake, autonomy worker,
risk policy, kernel, ToolRPC server, tool loop and tool-offering table. The stand-ins are
the orchestrator shell around the job runner, the model and the two tool handlers. The
webhook and script-wake rows reproduce the origin binding their entry points make
(``bind_turn_action_origin``); they do not drive the HTTP route. Nothing reaches a network.

What this file does not claim:

* The doors a turn comes through by name (webhook, website visitor, API and MCP clients, room
  members, other agents, heartbeats, loops and board tasks) are in
  ``tests/test_h676_network_doors.py``, with the owner's queue-or-deny choice per door.
* The rows hold while the owner has not handed approvals to a standing policy (Smart
  approvals, a reusable consent). Those are the owner's own earlier decisions; they are
  off here, as they are by default. A scheduled script's card is one the Smart-approvals
  judge can decide with nobody present once the owner switches it on; a test below pins
  that it is eligible.

Covered elsewhere and not repeated: a synchronous card nobody answers expires as a denial
and refuses a late approval (``tests/test_h487_action_reasons.py``); a URL monitor hop
under enforced mediation stays blocked until accepted (``tests/test_job_url_executor.py``).
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import pytest  # noqa: E402

from agents.core import estop  # noqa: E402
from agents.core import tool_profiles as tp  # noqa: E402
from agents.core.action_origin import (  # noqa: E402
    bind_action_origin,
    bind_turn_action_origin,
    current_action_origin,
    reset_action_origin,
)
from agents.core.agent_runtime import AgentToolRuntime  # noqa: E402
from agents.core.autonomy.jobs import JobRunner, JobStore  # noqa: E402
from agents.core.autonomy.jobs_scripts import ScriptSubmissionRefused  # noqa: E402
from agents.core.autonomy.jobs_url import URLMonitorExecutor  # noqa: E402
from agents.core.autonomy.policy import AutonomyPolicy, RiskTier  # noqa: E402
from agents.core.autonomy.queue import TaskQueue, TaskQueueError  # noqa: E402
from agents.core.autonomy.smart_approvals import terminal_args  # noqa: E402
from agents.core.autonomy.task_approval_judge import TaskApprovalJudge  # noqa: E402
from agents.core.autonomy.worker import AutonomyWorker  # noqa: E402
from agents.core.autonomy_coordinator import AutonomyCoordinator  # noqa: E402
from agents.core.kernel import Action, Verdict, authorize  # noqa: E402
from agents.core.kernel.binding import make_action_kernel  # noqa: E402
from agents.core.kernel.unattended import DENY, QUEUE, unattended_door  # noqa: E402
from agents.core.llm.tool_protocol import ToolCall, ToolTurn  # noqa: E402
from agents.core.orchestrator import current_principal  # noqa: E402
from agents.core.tool_rpc import ToolRPCServer  # noqa: E402

#: A kind the risk policy classifies READ_ONLY, so in the default ``auto`` mode the policy
#: alone would let it act. Whatever keeps it from running below is the unattended origin.
READ_ONLY_KIND = "monitor.check"

#: What the scheduler files for a script (``jobs_scripts.ScriptRuntime.fire``).
SCRIPT_PAYLOAD = {"tool": "terminal_run", "target": "terminal_run",
                  "args": {"target": "local-host", "command": "python -I -c pass", "timeout": 60}}

#: What the scheduler files for a URL monitor's first hop (``jobs_url.initial_payload``).
URL_PAYLOAD = {"plugin": "job-url-monitor", "method": "GET", "url": "https://example.com/watch",
               "monitor": {"job_id": "one", "generation": 0, "attempt_id": 1, "hop": 0},
               "representation": "utf-8-identity"}

DEFAULT_SETTINGS = lambda key, default: default  # noqa: E731 — a fresh install

#: The origin label each of the scheduler's doors binds (``jobs.JobRunner._task``,
#: ``jobs_scripts.ScriptAttempts.reserve`` and ``ScriptRuntime.propose_url``).
QUEUE_DOORS = {
    "job-task": "inbound:job:0123456789ab",
    "job-script": "job-script:0123456789ab:7",
    "job-url-monitor": "job-script:0123456789ab:7:hop:2",
}

#: Labels that carry a scheduler prefix but name no door the scheduler has.
UNKNOWN_SCHEDULER_LABELS = [
    "inbound:job:", "inbound:job:ab cd", "inbound:job:0123456789ab:7", "job-script:0123456789ab",
    "job-script::7", "job-script:0123456789ab:seven", "job-script:0123456789ab:7:hop:",
    "job-script:0123456789ab:7:hop:2:extra", "Job-Script:0123456789ab:7", "INBOUND:JOB:0123456789ab",
    " job-script:0123456789ab:7", "job-script:0123456789ab:7\n",
]


def _settings(**on):
    """A settings reader with the named ``llm.*`` keys set, everything else at its default."""
    values = {f"llm.{key}": value for key, value in on.items()}
    return lambda key, default: values.get(key, default)


class _AuditLog:
    """The worker's audit sink (``audit.log(event, data)``)."""

    def __init__(self):
        self.rows: list[tuple[str, dict]] = []

    def log(self, event, data):
        self.rows.append((event, dict(data)))

    def events(self, name: str) -> list[dict]:
        return [data for event, data in self.rows if event == name]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """The real queue, policy and worker of a default install, with nobody reachable: no
    notifier, no approval judge, no consent, the kernel flag and mediation off."""
    monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
    monkeypatch.delenv("JARVIS_SMART_APPROVALS", raising=False)
    monkeypatch.setattr(estop, "check_paused", lambda component, logger: False)
    queue = TaskQueue(db_path=str(tmp_path / "autonomy.db")).initialize()
    ran: list[int] = []

    async def executor(task):
        ran.append(task.id)
        return {"ok": True, "echo": task.kind}

    audit = _AuditLog()
    worker = AutonomyWorker(queue, policy=AutonomyPolicy(), executor=executor, audit=audit)
    assert worker.notifier is None and queue.mediation_mode == "off"
    yield SimpleNamespace(queue=queue, worker=worker, ran=ran, audit=audit)
    queue.close()


async def _nobody_answers(rig, *, ticks: int = 3) -> None:
    """Let the worker run with no decision arriving; nothing may execute."""
    for _ in range(ticks):
        summary = await rig.worker.tick()
        assert summary["ran"] == 0 and summary["done"] == 0, summary
    assert rig.ran == []
    for status in ("approved", "running", "done"):
        assert rig.queue.list(status=status) == [], status


def _assert_queued(rig, task_id: int, *, origin: str):
    """The ``queue`` disposition: one blocked ask-tier card the policy filed, in the inbox."""
    task = rig.queue.get(task_id)
    assert task.status == "blocked" and task.autonomy_level == "ask", (task.status, task.autonomy_level)
    assert (task.decided_by, task.decision) == ("policy", "needs-approval")
    assert task.human_decision is None
    assert task.origin == origin
    assert task_id in {pending.id for pending in rig.queue.pending_decisions()}
    return task


# ── the rig can grant: the tests below do not pass because nothing ever runs ──


async def test_the_same_request_from_the_owners_own_surface_is_granted_and_runs(rig):
    task_id = rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "owner check", payload={},
                                        risk_tier=0, autonomy_level="act", origin="generated")
    task = rig.queue.get(task_id)
    assert task.status == "approved" and (task.decided_by, task.decision) == ("policy", "auto-act")
    summary = await rig.worker.tick()
    assert summary["done"] == 1 and rig.ran == [task_id]
    assert rig.queue.get(task_id).status == "done"


# ── the kernel's table: one disposition per unattended origin label ─────────


@pytest.mark.parametrize(("name", "origin"), sorted(QUEUE_DOORS.items()))
def test_each_scheduler_door_is_defined_to_queue(name, origin):
    door = unattended_door(origin)
    assert door is not None and (door.name, door.disposition) == (name, QUEUE)


@pytest.mark.parametrize("origin", UNKNOWN_SCHEDULER_LABELS)
def test_a_label_with_a_scheduler_prefix_that_names_no_door_is_defined_to_deny(origin):
    door = unattended_door(origin)
    assert door is not None and door.disposition == DENY


@pytest.mark.parametrize("origin", ["generated", "manual", "inbound", "web", "external",
                                    "recall:untrusted", "inbound:jobs:0123456789ab", "job:0123",
                                    "", None, 7])
def test_a_label_the_table_does_not_name_is_left_to_the_ordinary_gates(origin):
    assert unattended_door(origin) is None


@pytest.mark.parametrize("origin", sorted(QUEUE_DOORS.values()))
@pytest.mark.parametrize("requested", ["act", "notify", "ask"])
async def test_the_intake_never_approves_a_scheduler_door_on_the_policy_alone(rig, origin, requested):
    """Both intakes, a kind the policy would let act, any level the producer asks for."""
    sync_id = rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "x", payload={}, risk_tier=0,
                                        autonomy_level=requested, origin=origin)
    task = await rig.worker.submit("jarvis", READ_ONLY_KIND, "y", payload={}, origin=origin,
                                   risk_tier=0)
    _assert_queued(rig, sync_id, origin=origin)
    _assert_queued(rig, task.id, origin=origin)
    assert rig.audit.events("autonomy.auto_approve") == []
    await _nobody_answers(rig)


@pytest.mark.parametrize("mode", ["auto", "ask", "off"])
@pytest.mark.parametrize("risk_tier", [0, 3])
@pytest.mark.parametrize("origin", sorted(QUEUE_DOORS.values()))
async def test_no_position_of_the_mode_dial_approves_a_scheduler_door(rig, mode, risk_tier, origin):
    """Every autonomy mode, under a policy whose every tier outcome is ``act``."""
    rig.worker.policy = AutonomyPolicy(mode=mode, tier_outcomes=dict.fromkeys(RiskTier, "act"))
    control = rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "owner", payload={},
                                        risk_tier=risk_tier, autonomy_level="act", origin="generated")
    granted = mode == "auto" or (mode == "ask" and risk_tier == 0)
    assert rig.queue.get(control).status == ("approved" if granted else "blocked")
    sync_id = rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "x", payload={},
                                        risk_tier=risk_tier, autonomy_level="act", origin=origin)
    task = await rig.worker.submit("jarvis", READ_ONLY_KIND, "y", payload={}, origin=origin,
                                   risk_tier=risk_tier)
    for _ in range(3):
        await rig.worker.tick()
    assert rig.ran == ([control] if granted else [])   # the policy did grant its own request
    _assert_queued(rig, sync_id, origin=origin)
    _assert_queued(rig, task.id, origin=origin)


@pytest.mark.parametrize("origin", sorted(QUEUE_DOORS.values()))
async def test_a_proposal_made_while_a_scheduler_door_is_bound_cannot_relabel_itself(rig, origin):
    token = bind_action_origin(origin)
    try:
        sync_id = rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "x", payload={}, risk_tier=0,
                                            autonomy_level="act", origin="generated")
        task = await rig.worker.submit("jarvis", READ_ONLY_KIND, "y", payload={},
                                       origin="generated", risk_tier=0)
    finally:
        reset_action_origin(token)
    _assert_queued(rig, sync_id, origin=origin)
    _assert_queued(rig, task.id, origin=origin)
    await _nobody_answers(rig)


@pytest.mark.parametrize("origin", UNKNOWN_SCHEDULER_LABELS)
async def test_the_intake_refuses_a_label_that_names_no_door_queues_nothing_and_audits_it(rig, origin):
    with pytest.raises(TaskQueueError, match="unattended origin"):
        rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "x", payload={}, risk_tier=0,
                                  autonomy_level="ask", origin=origin)
    with pytest.raises(TaskQueueError, match="unattended origin"):
        await rig.worker.submit("jarvis", READ_ONLY_KIND, "y", payload={}, origin=origin, risk_tier=0)
    assert rig.queue.list() == []
    refused = rig.audit.events("autonomy.unattended.refused")
    assert [(row["origin"], row["kind"], row["door"]) for row in refused] == [
        (origin, READ_ONLY_KIND, "unknown")] * 2
    await _nobody_answers(rig)


#: Untrusted origins a turn can bind: a webhook, API or chat delivery, and a tainted recall.
BOUND_UNTRUSTED = ["inbound", "recall:untrusted"]


@pytest.mark.parametrize("bound", BOUND_UNTRUSTED)
@pytest.mark.parametrize("origin", ["job-script:bogus", *UNKNOWN_SCHEDULER_LABELS])
async def test_a_bound_untrusted_origin_never_turns_a_label_that_names_no_door_into_a_card(
        rig, bound, origin):
    """The bound origin still replaces the passed label for taint marking; it does not hide it."""
    token = bind_action_origin(bound)
    try:
        with pytest.raises(TaskQueueError, match="unattended origin"):
            rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "x", payload={}, risk_tier=0,
                                      autonomy_level="ask", origin=origin)
        with pytest.raises(TaskQueueError, match="unattended origin"):
            await rig.worker.submit("jarvis", READ_ONLY_KIND, "y", payload={}, origin=origin,
                                    risk_tier=0)
    finally:
        reset_action_origin(token)
    assert rig.queue.list() == []
    refused = rig.audit.events("autonomy.unattended.refused")
    assert [(row["origin"], row["effective_origin"], row["door"]) for row in refused] == [
        (origin, bound, "unknown")] * 2
    await _nobody_answers(rig)


@pytest.mark.parametrize("origin", ["job-script:bogus", *UNKNOWN_SCHEDULER_LABELS])
async def test_a_label_that_names_no_door_bound_on_the_context_is_refused_whatever_is_passed(
        rig, origin):
    token = bind_action_origin(origin)
    try:
        for passed in ("inbound", "generated"):
            with pytest.raises(TaskQueueError, match="unattended origin"):
                rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "x", payload={}, risk_tier=0,
                                          autonomy_level="ask", origin=passed)
            with pytest.raises(TaskQueueError, match="unattended origin"):
                await rig.worker.submit("jarvis", READ_ONLY_KIND, "y", payload={}, origin=passed,
                                        risk_tier=0)
    finally:
        reset_action_origin(token)
    assert rig.queue.list() == []
    refused = rig.audit.events("autonomy.unattended.refused")
    assert [(row["origin"], row["door"]) for row in refused] == [(origin, "unknown")] * 4
    await _nobody_answers(rig)


@pytest.mark.parametrize("bound", BOUND_UNTRUSTED)
@pytest.mark.parametrize("origin", sorted(QUEUE_DOORS.values()))
async def test_a_door_label_under_a_bound_untrusted_origin_is_queued_not_refused(rig, bound, origin):
    """The control for the two tests above: the card is filed under the bound origin, tainted."""
    token = bind_action_origin(bound)
    try:
        sync_id = rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "x", payload={}, risk_tier=0,
                                            autonomy_level="act", origin=origin)
        task = await rig.worker.submit("jarvis", READ_ONLY_KIND, "y", payload={}, origin=origin,
                                       risk_tier=0)
    finally:
        reset_action_origin(token)
    for task_id in (sync_id, task.id):
        assert _assert_queued(rig, task_id, origin=bound).payload.get("tainted") is True
    assert rig.audit.events("autonomy.unattended.refused") == []
    await _nobody_answers(rig)


async def test_a_card_from_a_scheduler_door_that_nobody_answers_expires_and_never_runs(rig):
    deadline = (datetime.now(UTC) + timedelta(days=1)).replace(microsecond=0)
    origin = QUEUE_DOORS["job-script"]
    task = await rig.worker.submit("jarvis", READ_ONLY_KIND, "y", payload={}, origin=origin,
                                   risk_tier=0, approval_deadline_at=deadline.isoformat())
    _assert_queued(rig, task.id, origin=origin)
    batch = rig.queue.expire_pending_approvals(now=deadline + timedelta(seconds=1))
    assert [expired.id for expired in batch.tasks] == [task.id]
    assert rig.queue.get(task.id).status == "expired"
    await _nobody_answers(rig)
    assert rig.queue.get(task.id).status == "expired"


@pytest.mark.parametrize("origin", sorted(QUEUE_DOORS.values()))
def test_the_kernel_never_grants_a_scheduler_door_on_the_policy_alone(origin):
    audit = _Audit()
    decision = authorize(Action(kind=READ_ONLY_KIND, payload={}, origin=origin),
                         policy=AutonomyPolicy(), audit=audit)
    assert decision.verdict is Verdict.QUEUE and decision.card is not None
    assert decision.reason.startswith("unattended origin (")
    (row,) = audit.rows
    assert row["action"] == f"authorize:{READ_ONLY_KIND}" and row["why"].startswith("queue:unattended")


@pytest.mark.parametrize("origin", UNKNOWN_SCHEDULER_LABELS)
@pytest.mark.parametrize("kind", [READ_ONLY_KIND, "toolrpc.terminal_run"])
def test_the_kernel_denies_a_label_that_names_no_door_and_records_it(origin, kind):
    """Whatever the policy says (act for the read, ask for the terminal), nothing is queued."""
    audit = _Audit()
    decision = authorize(Action(kind=kind, payload={}, origin=origin),
                         policy=AutonomyPolicy(), audit=audit)
    assert decision.verdict is Verdict.DENY and decision.card is None
    (row,) = audit.rows
    assert row["why"].startswith("deny:unattended origin (")


def test_an_approval_the_owner_recorded_still_runs_an_approved_scheduled_script():
    """The table only tightens: the sealed receipt of the exact approved task still grants."""
    action = Action(kind="terminal.exec", origin=QUEUE_DOORS["job-script"],
                    payload={"approved_task_id": 7, "command": "python -I -c pass"})
    granted = authorize(action, policy=AutonomyPolicy(), approval_check=lambda seen: seen == action)
    assert granted.verdict is Verdict.GRANT and granted.task_id == 7
    unproven = authorize(action, policy=AutonomyPolicy(), approval_check=lambda seen: False)
    assert unproven.verdict is Verdict.QUEUE


# ── scheduled job, ``task`` action: queue ────────────────────────────────────


class _Scheduler:
    running = True

    def __init__(self):
        self.jobs: dict[str, dict] = {}

    def add_job(self, func, trigger, **kwargs):
        self.jobs[kwargs["id"]] = {"func": func, "trigger": trigger, **kwargs}

    def remove_job(self, job_id):
        del self.jobs[job_id]

    def get_jobs(self):
        return [SimpleNamespace(id=job_id) for job_id in self.jobs]


def _runner(store, *, process=None, tool_rpc=None):
    async def unused(prompt, agent="jarvis", channel="internal"):
        raise AssertionError("this job does not call a model")

    orch = SimpleNamespace(channels={}, get_setting=lambda key, default=None: default,
                           process=process or unused, tool_rpc=tool_rpc)
    scheduler = _Scheduler()
    return JobRunner(store, orch=orch, scheduler=lambda: scheduler, now=lambda: 1000.0,
                     quiet=lambda: False)


@pytest.fixture
def store(tmp_path):
    jobs = JobStore(tmp_path / "jobs.db")
    yield jobs
    jobs.close()


async def test_a_job_task_action_is_queued_for_the_owner_and_never_runs_unanswered(rig, store):
    runner = _runner(store)
    runner.bind_task_intake(submit=rig.worker.govern_enqueue)  # as the coordinator binds it
    job = runner.create(name="nightly check", schedule_text="every day at 23",
                        action={"type": "task", "kind": READ_ONLY_KIND, "title": "nightly check",
                                "payload": {}, "risk_tier": 0})

    run = await runner.fire(job.id)

    assert run.status == "ok" and run.summary.startswith("queued task #")
    (task,) = rig.queue.list()
    assert run.summary == f"queued task #{task.id} for the autonomy policy to decide"
    _assert_queued(rig, task.id, origin=f"inbound:job:{job.id}")
    await _nobody_answers(rig)
    _assert_queued(rig, task.id, origin=f"inbound:job:{job.id}")


@pytest.mark.parametrize("requested", ["act", "notify", "ask"])
def test_a_job_origin_is_never_auto_approved_whatever_level_the_caller_asks(rig, requested):
    """The label alone is enough: the runner's own ``ask`` is a second guard, not the only one."""
    origin = "inbound:job:0123456789abcdef"
    task_id = rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "x", payload={}, risk_tier=0,
                                        autonomy_level=requested, origin=origin)
    _assert_queued(rig, task_id, origin=origin)


async def test_a_job_origin_bound_on_the_context_outranks_a_trusted_label(rig):
    """A proposal made while a job's origin is bound cannot relabel itself as the hub's own."""
    origin = "inbound:job:0123456789abcdef"
    token = bind_action_origin(origin)
    try:
        sync_id = rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "x", payload={}, risk_tier=0,
                                            autonomy_level="act", origin="generated")
        task = await rig.worker.submit("jarvis", READ_ONLY_KIND, "y", payload={},
                                       origin="generated", risk_tier=0)
    finally:
        reset_action_origin(token)
    _assert_queued(rig, sync_id, origin=origin)
    _assert_queued(rig, task.id, origin=origin)
    await _nobody_answers(rig)


# ── scheduled script: queue, or deny when the governed terminal is not enabled ──


def _coordinator(rig) -> AutonomyCoordinator:
    coordinator = object.__new__(AutonomyCoordinator)
    coordinator._orch = SimpleNamespace(autonomy=rig.worker)
    return coordinator


async def test_a_scheduled_script_is_queued_for_the_owner_and_never_runs_unanswered(rig, monkeypatch):
    monkeypatch.setenv("JARVIS_TERMINAL_TARGETS", "1")
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "1")
    origin = "job-script:0123456789abcdef:7"

    task_id = _coordinator(rig)._submit_job_script(dict(SCRIPT_PAYLOAD), origin)

    task = _assert_queued(rig, task_id, origin=origin)
    assert task.kind == "toolrpc.terminal_run" and task.risk_tier == 3
    assert task.payload == SCRIPT_PAYLOAD
    await _nobody_answers(rig)
    _assert_queued(rig, task_id, origin=origin)


@pytest.mark.parametrize("flags", [(), ("JARVIS_TERMINAL_TARGETS",), ("JARVIS_TERMINAL_LOCAL_HOST",)])
def test_a_scheduled_script_is_refused_not_queued_without_the_governed_terminal(rig, monkeypatch, flags):
    for name in ("JARVIS_TERMINAL_TARGETS", "JARVIS_TERMINAL_LOCAL_HOST"):
        monkeypatch.delenv(name, raising=False)
    for name in flags:
        monkeypatch.setenv(name, "1")
    with pytest.raises(ScriptSubmissionRefused):
        _coordinator(rig)._submit_job_script(dict(SCRIPT_PAYLOAD), "job-script:0123456789abcdef:7")
    assert rig.queue.list() == []


def test_smart_approvals_the_owner_switches_on_can_decide_a_scheduled_script_card(rig, monkeypatch):
    """The exception ``kernel/unattended.py`` and the owner doc name. Smart approvals is off
    here, as by default, so nothing decides this card; but the card is the exact terminal
    request the judge reviews, so with ``JARVIS_SMART_APPROVALS`` on it can be approved
    while nobody is there."""
    monkeypatch.setenv("JARVIS_TERMINAL_TARGETS", "1")
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "1")
    task_id = _coordinator(rig)._submit_job_script(dict(SCRIPT_PAYLOAD), "job-script:0123456789abcdef:7")
    card = _assert_queued(rig, task_id, origin="job-script:0123456789abcdef:7")
    snapshot = TaskApprovalJudge(rig.queue, worker=rig.worker)._snapshot(card)
    assert snapshot is not None and terminal_args(snapshot) == SCRIPT_PAYLOAD["args"]


# ── URL monitor on an install without enforced mediation: deny ───────────────


def test_a_url_monitor_is_refused_not_queued_without_enforced_mediation(rig):
    adapter = URLMonitorExecutor(rig.worker, kernel=lambda *args, **kwargs: None,
                                 redact=lambda text: text, current=lambda payload: True)
    with pytest.raises(ScriptSubmissionRefused) as refused:
        adapter.submit(dict(URL_PAYLOAD), "job-script:one:1:hop:0")
    # Refused for this reason, not by a later check (the mediation signer also refuses).
    assert getattr(refused.value.__cause__, "reason", None) == "enforced_mediation_unavailable"
    assert rig.queue.list() == []


# ── the owner's choice for the scheduler's own doors ─────────────────────────


@pytest.mark.parametrize(("name", "origin"), sorted(QUEUE_DOORS.items()))
async def test_the_owner_can_have_a_scheduler_door_refused_and_the_others_stay(rig, name, origin):
    rig.worker.unattended_policy = lambda: {name: "deny"}
    for other, label in QUEUE_DOORS.items():
        if other != name:
            _assert_queued(rig, rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "x", {}, 0, "act", label),
                           origin=label)
    waiting = len(rig.queue.list())
    for passed, bound in ((origin, "generated"), ("generated", origin)):
        token = bind_action_origin(bound)
        try:
            with pytest.raises(TaskQueueError, match="security.unattended_policy"):
                rig.worker.govern_enqueue("jarvis", READ_ONLY_KIND, "x", {}, 0, "act", passed)
            with pytest.raises(TaskQueueError, match="nothing was queued"):
                await rig.worker.submit("jarvis", READ_ONLY_KIND, "x", {}, origin=passed)
        finally:
            reset_action_origin(token)
    assert len(rig.queue.list()) == waiting
    assert [row["door"] for row in rig.audit.events("autonomy.unattended.refused")] == [name] * 4


async def test_a_job_whose_door_is_closed_fails_with_the_reason_and_waits_for_nothing(rig, store, tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_TERMINAL_TARGETS", "1")
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "1")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "watch.py").write_text("print('ready')\n", encoding="utf-8")
    rig.worker.unattended_policy = lambda: {"job-task": "deny", "job-script": "deny"}
    runner = _runner(store)
    runner.bind_task_intake(submit=rig.worker.govern_enqueue)
    runner.bind_scripts(submit=_coordinator(rig)._submit_job_script, get=rig.queue.get,
                        find=lambda origin: rig.queue.list(origin=origin, limit=2))
    task = runner.create(name="task", schedule_text="every day at 23",
                         action={"type": "task", "kind": READ_ONLY_KIND, "title": "t", "payload": {}, "risk_tier": 0})
    script = runner.create(name="script", schedule_text="every day at 23", options={"script": "watch.py", "no_agent": True},
                           action={"type": "ask", "prompt": "", "deliver": False})
    for job in (task, script):
        run = await runner.fire(job.id)
        assert run.status == "failed" and "security.unattended_policy" in run.summary, run
    assert rig.queue.list() == []
    open_attempts = store._conn.execute(
        "SELECT COUNT(*) FROM job_script_attempts WHERE state NOT IN ('done','failed')").fetchone()[0]
    assert open_attempts == 0                      # the script's attempt ended; the next run starts afresh


# ── the kernel, when it is on: an unattended request is never a GRANT ────────


class _Audit:
    def __init__(self):
        self.rows: list[dict] = []

    def record(self, **row):
        self.rows.append(row)


@pytest.mark.parametrize(
    ("kind", "payload", "origin"),
    [
        # The same READ_ONLY request the control below is granted, from a job.
        (READ_ONLY_KIND, {}, "inbound:job:0123456789abcdef"),
        # What the scheduler really files for a script and for a URL monitor hop.
        ("toolrpc.terminal_run", SCRIPT_PAYLOAD, "job-script:0123456789abcdef:7"),
        ("plugin.egress", URL_PAYLOAD, "job-script:one:1:hop:0"),
        # A webhook delivery or a script-wake turn.
        (READ_ONLY_KIND, {}, "inbound"),
    ],
)
def test_the_kernel_queues_an_unattended_request_and_records_that_it_did(kind, payload, origin):
    audit = _Audit()
    decision = authorize(Action(kind=kind, payload=dict(payload), origin=origin),
                         policy=AutonomyPolicy(), audit=audit)
    assert decision.verdict is Verdict.QUEUE and decision.task_id is None
    (row,) = audit.rows
    assert row["action"] == f"authorize:{kind}" and row["why"].startswith("queue:")

    owner = authorize(Action(kind=READ_ONLY_KIND, payload={}, origin="generated"),
                      policy=AutonomyPolicy())
    assert owner.verdict is Verdict.GRANT  # the control: the kernel does grant this kind


async def test_with_the_kernel_on_a_job_task_action_is_still_queued_and_the_decision_is_audited(
        rig, store, monkeypatch):
    """The bound kernel is consulted at intake with the job's origin; its QUEUE is on record."""
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    audit = _Audit()
    orch = SimpleNamespace(autonomy=rig.worker, kill_switch=None, capabilities=None,
                           intent_log=audit, budget_ledger=None, loop_detector=None)
    rig.worker.bind_mediation(make_action_kernel(orch), None)
    runner = _runner(store)
    runner.bind_task_intake(submit=rig.worker.govern_enqueue)
    job = runner.create(name="nightly check", schedule_text="every day at 23",
                        action={"type": "task", "kind": READ_ONLY_KIND, "title": "nightly check",
                                "payload": {}, "risk_tier": 0})

    run = await runner.fire(job.id)

    assert run.status == "ok", run.summary
    (task,) = rig.queue.list()
    _assert_queued(rig, task.id, origin=f"inbound:job:{job.id}")
    decisions = [row["why"] for row in audit.rows if row["action"] == f"authorize:{READ_ONLY_KIND}"]
    assert decisions and all(why.startswith("queue:") for why in decisions), audit.rows
    await _nobody_answers(rig)


# ── the model turn an unattended door runs ───────────────────────────────────


class _Backend:
    """A model that asks for the approval-bound tool once, then answers."""

    supports_tools = True

    def __init__(self):
        self.script = [("actuate", {"q": "x"})]
        self.tools_seen: list[list[str]] = []
        self.read = ""

    async def generate_tool_turn(self, **kwargs):
        self.tools_seen.append([tool.name for tool in kwargs["tools"]])
        self.read = str(kwargs["messages"][-1])
        if self.script:
            name, args = self.script.pop(0)
            return ToolTurn(
                tool_calls=(ToolCall(id=f"c{len(self.tools_seen)}", name=name,
                                     raw_arguments=json.dumps(args), arguments=args),),
                finish_reason="tool_calls",
            )
        return ToolTurn(content="done", finish_reason="stop")


def _tool_server(rig, handled: list):
    """One ungated tool and one approval-bound tool, filed through the governed intake."""
    server = ToolRPCServer(enqueue=rig.worker.govern_enqueue)

    async def lookup(args):
        handled.append(("lookup", dict(args)))
        return {"found": True}

    async def actuate(args):
        handled.append(("actuate", dict(args)))
        return {"did": True}

    schema = {"type": "object", "properties": {"q": {"type": "string"}}}
    server.register_tool("lookup", lookup, description="Look.", input_schema=schema)
    server.register_tool("actuate", actuate, gated=True, description="Act.", input_schema=schema)
    return server


async def _model_turn(server, settings):
    """One turn of the real tool loop under the *current* context, as the hub wires it: the
    posture comes from the turn's principal and action origin, read when the turn runs."""
    resolver = tp.ToolProfileResolver(settings=settings, principal=current_principal,
                                      origin=current_action_origin)
    runtime = AgentToolRuntime(server, enabled=lambda: True, tool_profile=resolver)
    backend, events = _Backend(), []
    reply = await runtime.run(agent_id="nerva", backend=backend, model="m", prompt="p", system="s",
                              max_tokens=64, temperature=0.1, event_sink=events.append)
    (profile,) = [event for event in events if event["event"] == "tool_profile"]
    refusals = [event["status"] for event in events
                if event["event"] == "tool_failed" and event["tool"] == "actuate"]
    return SimpleNamespace(reply=reply, offered=backend.tools_seen[0], refusals=refusals, read=backend.read,
                           posture=f"{profile['surface']}/{profile['principal']}")


async def _fire_ask_job(rig, store, settings, handled):
    """Fire a real scheduled ``ask`` job; its model turn is the real tool loop."""
    server = _tool_server(rig, handled)
    seen = {}

    async def process(prompt, agent="jarvis", channel="internal"):
        seen["channel"], seen["origin"] = channel, current_action_origin()
        seen["turn"] = await _model_turn(server, settings)
        return seen["turn"].reply

    runner = _runner(store, process=process, tool_rpc=server)
    job = runner.create(name="inbox", schedule_text="every 2 hours",
                        action={"type": "ask", "prompt": "check the inbox", "deliver": False})
    run = await runner.fire(job.id)
    assert run.status == "ok", run.summary
    assert seen["channel"] == "job"
    return seen


async def test_a_job_model_turn_is_refused_an_approval_bound_tool_by_default(rig, store):
    handled: list = []
    seen = await _fire_ask_job(rig, store, DEFAULT_SETTINGS, handled)

    turn = seen["turn"]
    assert seen["origin"] == "generated"           # the scheduler binds no inbound origin
    assert turn.posture == "internal/system"       # no human present, the hub's own turn
    assert turn.offered == ["lookup"]              # the approval-bound tool is not on the table
    assert turn.refusals == ["tool_not_allowed"]   # and asking for it anyway is refused
    assert handled == [] and rig.queue.list() == []  # deny: nothing ran, nothing was queued
    await _nobody_answers(rig)


async def test_a_job_model_turn_at_a_door_the_owner_closed_is_told_why_and_what_to_do(rig, store):
    rig.worker.unattended_policy = lambda: {"job-turn": "deny"}
    handled: list = []
    seen = await _fire_ask_job(rig, store, _settings(internal_actuation=True), handled)
    turn = seen["turn"]
    assert turn.offered == ["actuate", "lookup"] and turn.refusals == ["unattended_origin_denied"]
    # what the model reads: the reason, the setting, and that it should go on another way
    for words in ("a scheduled job", "security.unattended_policy", "needs no approval"):
        assert words in turn.read
    assert turn.reply == "done"                    # and its turn goes on
    assert handled == [] and rig.queue.list() == []


async def test_a_job_model_turn_the_owner_opened_queues_a_card_and_runs_nothing(rig, store):
    handled: list = []
    seen = await _fire_ask_job(rig, store, _settings(internal_actuation=True), handled)

    turn = seen["turn"]
    assert turn.posture == "internal/system" and turn.offered == ["actuate", "lookup"]
    assert turn.refusals == ["approval_required"]
    assert handled == []                           # the tool itself did not run
    (task,) = rig.queue.list()
    _assert_queued(rig, task.id, origin="generated")
    assert task.kind == "toolrpc.actuate" and task.risk_tier == 3
    await _nobody_answers(rig)
    assert handled == []


@pytest.mark.parametrize("channel", ["webhook", "job"])
async def test_a_webhook_or_script_wake_turn_is_refused_whatever_the_owner_switched_on(rig, channel):
    """``Orchestrator.handle_input`` (a webhook delivery) and the script-wake phase of a job
    bind the turn's origin from the channel; neither names a principal."""
    handled: list = []
    server = _tool_server(rig, handled)
    everything_on = _settings(internal_actuation=True, inbound_actuation=True,
                              guest_tools=["lookup", "actuate"])
    token = bind_turn_action_origin(channel)
    try:
        assert current_action_origin() == "inbound"
        turn = await _model_turn(server, everything_on)
    finally:
        reset_action_origin(token)

    assert turn.posture == "inbound/guest"
    assert turn.offered == ["lookup"] and turn.refusals == ["tool_not_allowed"]
    assert handled == [] and rig.queue.list() == []
    await _nobody_answers(rig)
