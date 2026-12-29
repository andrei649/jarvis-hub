"""Exact task kinds use task-persisted kernel authority before they run.

``research`` reaches web search; the health, log and technology scout notices are recorded
and nothing else runs for them.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from threading import Lock
from types import SimpleNamespace

import pytest

from agents.core.autonomy.digest import build_morning_brief
from agents.core.autonomy.executor import TaskExecutor
from agents.core.autonomy.log_scanner import LogBugScanner
from agents.core.autonomy.mediation import DetachedHMACSigner, MonotonicHeadAnchor
from agents.core.autonomy.observer import (
    ProactiveObserver,
    ServiceProbe,
    ServiceSpec,
    Severity,
    Signal,
)
from agents.core.autonomy.policy import AutonomyPolicy
from agents.core.autonomy.queue import TaskQueue, TaskQueueError, TaskStatus
from agents.core.autonomy.tech_scout import TechScout
from agents.core.autonomy.watchers import EmailProbe, EventWatcher
from agents.core.autonomy.worker import AutonomyWorker
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.kernel import Decision, Verdict
from agents.core.kernel.binding import MediationKernelBridge
from agents.core.kernel.registry import Mediation, classify
from agents.core.scheduler_service import SchedulerService
from agents.core.security import taint

_KEY = b"research-mediation-test-key-with-enough-bytes"


class _HeadStore:
    def __init__(self):
        self._head = None
        self._lock = Lock()

    def read(self):
        with self._lock:
            return self._head

    def compare_and_swap(self, expected, replacement):
        with self._lock:
            if self._head != expected:
                return False
            self._head = replacement
            return True


@pytest.fixture
def make_queue(tmp_path):
    queues = []

    def create(mode="enforce"):
        path = tmp_path / f"{mode}-{len(queues)}.db"
        store = _HeadStore()
        signer = DetachedHMACSigner(
            lambda body: hmac.new(_KEY, body, hashlib.sha256).hexdigest()
        )
        queue = TaskQueue(
            str(path),
            mediation_mode=mode,
            mediation_signer=signer,
            mediation_head_anchor=MonotonicHeadAnchor(store.read, store.compare_and_swap),
            mediation_scope="global",
        ).initialize()
        queues.append(queue)
        return queue, signer

    yield create
    for queue in queues:
        queue.close()


def _worker(queue, signer, verdict, *, outcome="act"):
    calls = []

    def decide(action):
        calls.append(action)
        return Decision(verdict, reason="test decision", tier=0)

    worker = AutonomyWorker(
        queue,
        policy=SimpleNamespace(decide=lambda _action: SimpleNamespace(
            outcome=outcome, tier=0, reason="read only"
        )),
        kernel=MediationKernelBridge(decide) if verdict is not None else None,
        mediation_signer=signer,
    )
    return worker, calls


def _search_executor(worker, calls):
    async def fake_websearch(task):
        calls.append(task.payload["query"])
        return {"status": "ok", "results": ["fake local result"]}

    executor = TaskExecutor(execution_guard=worker.execution_allowed).register(
        "research", fake_websearch
    )
    worker.executor = executor.execute
    return executor


def test_exact_research_classifies_as_kernel_and_unknown_stays_unknown(make_queue):
    queue, _signer = make_queue()
    assert classify("research") is Mediation.KERNEL
    assert queue.classify_mediation("research") is True
    assert classify("research.extra") is None
    assert queue.classify_mediation("research.extra") is None
    for kind in ("research", "research.extra"):
        with pytest.raises(TaskQueueError, match="requires mediation"):
            queue.enqueue("jarvis", kind, "Research", {"query": "probe"})
    assert queue.list() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verdict", "expected_status"),
    [(Verdict.GRANT, TaskStatus.APPROVED), (Verdict.QUEUE, TaskStatus.BLOCKED)],
)
async def test_governed_research_receipt_and_private_execution_permit(
    make_queue, monkeypatch, verdict, expected_status
):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    queue, signer = make_queue()
    worker, kernel_calls = _worker(queue, signer, verdict)
    searches = []
    executor = _search_executor(worker, searches)

    task = await worker.submit(
        "jarvis", "research", "Research local probe", {"query": "harbor"},
        attention_mode="none",
    )
    assert len(kernel_calls) == 1
    assert kernel_calls[0].kind == "research"
    assert kernel_calls[0].payload == {"query": "harbor"}
    assert task.status == expected_status.value
    assert task.mediation_receipt["verdict"] == verdict.value
    assert task.mediation_receipt["kind"] == "research"
    assert queue.verified_mediation_stats()["authorized_enqueue"] == 1

    # A valid persisted task still cannot call the adapter outside the worker's
    # private, single-use permit. QUEUE additionally needs an owner acceptance.
    assert await executor.execute(task) == {
        "status": "refused", "reason": "mediation_execution_context_required"
    }
    assert searches == []
    if verdict is Verdict.QUEUE:
        await worker.apply_decision(task.id, "accept", decided_by="owner")
    summary = await worker.tick()
    assert summary["done"] == 1
    assert queue.get(task.id).status == TaskStatus.DONE.value
    assert searches == ["harbor"]
    assert queue.verified_mediation_stats()["governed"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", [Verdict.DENY, None])
async def test_research_deny_or_missing_kernel_refuses_before_persistence(
    make_queue, monkeypatch, verdict
):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    queue, signer = make_queue()
    worker, calls = _worker(queue, signer, verdict)
    searches = []
    _search_executor(worker, searches)
    with pytest.raises(TaskQueueError, match="refused|denied|unavailable"):
        await worker.submit(
            "jarvis", "research", "Research local probe", {"query": "harbor"},
            attention_mode="none",
        )
    assert len(calls) == (0 if verdict is None else 1)
    assert queue.list() == []
    assert searches == []


@pytest.mark.asyncio
async def test_research_persisted_tuple_tamper_never_reaches_search(make_queue, monkeypatch):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    queue, signer = make_queue()
    worker, _calls = _worker(queue, signer, Verdict.GRANT)
    searches = []
    _search_executor(worker, searches)
    task = await worker.submit(
        "jarvis", "research", "Research local probe", {"query": "harbor"},
        attention_mode="none",
    )
    queue._conn.execute("UPDATE tasks SET payload=? WHERE id=?", ('{"query":"changed"}', task.id))
    queue._conn.commit()
    summary = await worker.tick()
    assert summary["done"] == 0
    assert searches == []
    assert queue.get(task.id).status == TaskStatus.QUARANTINED.value


def test_off_compatibility_and_hold_refusal(make_queue):
    off, _ = make_queue("off")
    assert off.enqueue("jarvis", "research", "Research", {"query": "harbor"}) == 1
    hold, _ = make_queue("hold")
    with pytest.raises(TaskQueueError, match="mediation hold"):
        hold.enqueue("jarvis", "research", "Research", {"query": "harbor"})
    assert hold.list() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        ("note", {"title": "Daily note", "content": "Shipped cleanly"}),
        ("summarize", {"text": "Long memo"}),
        ("restart_service", {"service": "hub"}),
    ],
)
async def test_ordinary_task_kinds_classify_and_execute_under_enforce_mediation(
    make_queue, monkeypatch, kind, payload
):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    queue, signer = make_queue("enforce")
    assert classify(kind) is Mediation.KERNEL
    assert queue.classify_mediation(kind) is True
    assert classify(f"{kind}.extra") is None

    worker, kernel_calls = _worker(queue, signer, Verdict.GRANT)
    executed = []

    async def fake_handler(task):
        executed.append((task.kind, dict(task.payload)))
        return {"status": "ok", "kind": task.kind}

    executor = TaskExecutor(execution_guard=worker.execution_allowed).register(
        kind, fake_handler
    )
    worker.executor = executor.execute

    with pytest.raises(TaskQueueError, match="requires mediation"):
        queue.enqueue("jarvis", kind, f"Run {kind}", payload)

    task = await worker.submit(
        "jarvis", kind, f"Run {kind}", payload, attention_mode="none"
    )
    assert len(kernel_calls) == 1
    assert kernel_calls[0].kind == kind
    assert task.mediation_receipt["kind"] == kind
    assert task.mediation_receipt["verdict"] == Verdict.GRANT.value
    assert await executor.execute(task) == {
        "status": "refused",
        "reason": "mediation_execution_context_required",
    }
    assert executed == []

    summary = await worker.tick()
    assert summary["done"] == 1
    assert queue.get(task.id).status == TaskStatus.DONE.value
    assert executed == [(kind, payload)]


# ── health, log and technology scout notices ─────────────────────────────────

_NOTICES = {
    "monitor.alert": ("generated", {"key": "service.qdrant", "risk_tier": 0}),
    "monitor.recovery": ("generated", {"key": "service.qdrant", "risk_tier": 0}),
    "monitor.log_spike": ("log_scanner", {"risk_tier": 0, "spike": True, "total_errors": 12}),
    "monitor.log_trend": ("log_scanner", {"risk_tier": 0, "new_codes": ["NET-1"]}),
    "monitor.log_daily": ("log_scanner", {"risk_tier": 0, "report_path": None}),
    "tech_scout.finding": ("websearch", {"url": "https://example.com/a", "source": "websearch"}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", _NOTICES)
async def test_a_notice_is_admitted_with_a_receipt_and_a_denied_one_is_refused(
    make_queue, monkeypatch, kind
):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    origin, payload = _NOTICES[kind]
    queue, signer = make_queue()
    with pytest.raises(TaskQueueError, match="requires mediation"):
        queue.enqueue("steve", kind, "Notice", payload)

    worker, kernel_calls = _worker(queue, signer, Verdict.GRANT)
    task = await worker.submit(
        "steve", kind, "Notice", payload, origin=origin, attention_mode="none"
    )
    assert [call.kind for call in kernel_calls] == [kind]
    assert task.mediation_receipt["kind"] == kind
    assert task.mediation_receipt["verdict"] == Verdict.GRANT.value
    assert queue.verified_mediation_stats()["authorized_enqueue"] == 1
    # Text from the web keeps its mark and waits for the owner even on a GRANT.
    from_web = origin == "websearch"
    assert taint.is_tainted(task.payload) is from_web
    assert task.status == (TaskStatus.BLOCKED if from_web else TaskStatus.APPROVED).value

    denied_queue, denied_signer = make_queue()
    denied, _calls = _worker(denied_queue, denied_signer, Verdict.DENY)
    with pytest.raises(TaskQueueError, match="refused|denied"):
        await denied.submit(
            "steve", kind, "Notice", payload, origin=origin, attention_mode="none"
        )
    assert denied_queue.list() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [
    "monitor.unknown", "monitor.", "monitor.alerts", "monitor.alert.extra", "Monitor.Alert",
    "monitor.log", "tech_scout", "tech_scout.findings",
])
async def test_a_kind_that_only_resembles_a_notice_stays_refused(make_queue, monkeypatch, kind):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    queue, signer = make_queue()
    worker, kernel_calls = _worker(queue, signer, Verdict.GRANT)
    assert classify(kind) is None
    with pytest.raises(TaskQueueError, match="requires mediation"):
        await worker.submit("steve", kind, "Notice", {"risk_tier": 0}, attention_mode="none")
    assert kernel_calls == [] and queue.list() == []


class _Rig:
    """The hub's own policy, kernel and executor around an enforce queue; only the outside
    (sockets, mailbox, web search, chat turn) is replaced."""

    def __init__(self, queue, signer):
        self.queue = queue
        self.halted = False
        self.outside = []
        self.up = False
        self.mail = []
        self.rows = []
        self.worker = AutonomyWorker(queue, policy=AutonomyPolicy(), mediation_signer=signer)

        async def search(query, max_results=5):
            self.outside.append(("search", query))
            return self.rows

        async def process(prompt, **_kwargs):
            self.outside.append(("turn", prompt))
            return "answer"

        self.orch = SimpleNamespace(
            agents={}, audit=None, autonomy=self.worker, autonomy_queue=queue,
            budget_ledger=None, capabilities=None, channel_inbox=None, channel_manager=None,
            channels={}, cognition=None, log_scanner=LogBugScanner(), loop_detector=None,
            intent_log=SimpleNamespace(record=lambda *_a, **_k: None, sign_detached=signer.sign),
            kill_switch=SimpleNamespace(is_halted=lambda _scope="global": self.halted),
            permission_gate=None, process=process, secret_broker=None,
            plugins={"websearch": SimpleNamespace(search=search, available=lambda: True)},
            get_setting=lambda _key, default=None: default,
        )
        self.worker.executor = AutonomyCoordinator(self.orch).build_executor().execute
        self.scheduler = SchedulerService(self.orch)
        self.observer = ProactiveObserver(self.worker, probes=[
            ServiceProbe([ServiceSpec("qdrant", 6333)], checker=lambda *_a: self.up)])

        async def list_messages(max_results=5):
            return self.mail

        self.watcher = EventWatcher(self.worker, [
            EmailProbe(SimpleNamespace(list_messages=list_messages))])
        self.scout = TechScout(self.worker, search, queries=["local engines"])

    def by_kind(self):
        found = {}
        for task in self.queue.list(limit=100):
            found.setdefault(task.kind, []).append(task)
        return found


@pytest.fixture
def rig(make_queue, monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    return _Rig(*make_queue())


def _log_errors(tmp_path, count):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    row = {"timestamp": time.time() - 5, "code": "NET-1", "severity": "error",
           "component": "gateway", "message": "refused"}
    (home / "problems.jsonl").write_text((json.dumps(row) + "\n") * count, encoding="utf-8")


@pytest.mark.asyncio
async def test_every_notice_of_the_hub_reaches_the_owner_under_enforce(rig, tmp_path):
    await rig.observer.observe()
    rig.up = True
    await rig.observer.observe()
    # A mail subject and a page title are written by strangers: line breaks, tabs, an edge
    # space or an endless line must not cost the owner the notice.
    rig.mail = [{"id": "m1", "from": "ops", "subject": "critical:\r\n\tdisk " + "x" * 900}]
    await rig.watcher.observe()
    _log_errors(tmp_path, 12)
    for scan in ("quick", "hourly", "daily"):
        assert await getattr(rig.scheduler, f"run_log_{scan}_scan")() is None
    rig.rows = [taint.mark({"url": "https://example.com/a", "title": "New\n engine ",
                            "snippet": "fast"}, source="websearch")]
    assert (await rig.scout.scan(enabled=True))["proposed"] == 1
    assert rig.outside.pop() == ("search", "local engines") and rig.outside == []

    tasks = rig.by_kind()
    assert set(tasks) == set(_NOTICES)
    service, mail = sorted(tasks["monitor.alert"], key=lambda task: task.id)
    assert "qdrant" in service.title
    assert "critical: disk xxx" in " ".join(mail.title.split())
    assert mail.title.endswith("…")
    for rows in tasks.values():
        for task in rows:
            assert task.mediation_receipt["kind"] == task.kind
            assert task.risk_tier == 0

    (finding,) = tasks["tech_scout.finding"]
    assert finding.title == "\U0001f52d New  engine"
    assert finding.status == TaskStatus.BLOCKED.value
    assert taint.is_tainted(finding.payload) and finding.payload["taint_source"] == "websearch"
    assert finding.mediation_receipt["verdict"] == Verdict.QUEUE.value
    await rig.worker.apply_decision(finding.id, "accept", decided_by="owner")

    summary = await rig.worker.tick(limit=20)
    assert (summary["done"], summary["failed"]) == (7, 0)
    # A notice is only recorded: no web search with its text, no model turn.
    assert rig.outside == []
    assert {task.status for rows in rig.by_kind().values() for task in rows} == {"done"}
    assert rig.queue.verified_mediation_stats()["governed"] == 7
    brief = build_morning_brief(rig.queue)
    for rows in tasks.values():
        for task in rows:
            assert f"`#{task.id}`" in brief


@pytest.mark.asyncio
async def test_an_engaged_kill_switch_refuses_a_notice_before_it_is_stored(rig):
    rig.halted = True
    assert (await rig.observer.observe())["submitted"] == 0
    assert rig.queue.list() == []


@pytest.mark.asyncio
async def test_an_observer_alert_with_an_unprintable_detail_is_kept(rig):
    rig.observer.probes = [lambda: [Signal("disk", healthy=False, severity=Severity.WARN,
                                           detail="\x00\x7f"), Signal("ram", healthy=False)]]
    assert (await rig.observer.observe())["submitted"] == 2
    assert sorted(task.title for task in rig.queue.list()) == ["disk", "ram"]


@pytest.mark.asyncio
async def test_half_an_emoji_in_a_subject_or_a_web_result_does_not_cost_the_notice(rig):
    rig.mail = [{"id": "m1", "from": "ops", "subject": "urgent \ud83d"}]
    assert (await rig.watcher.observe())["submitted"] == 1
    rig.rows = [taint.mark({"url": "https://example.com/a", "title": "cut \ud83d",
                            "snippet": "cut \ud83d"}, source="websearch")]
    assert (await rig.scout.scan(enabled=True))["proposed"] == 1
    tasks = rig.by_kind()
    assert tasks["monitor.alert"][0].title.endswith("'urgent ?'")
    (finding,) = tasks["tech_scout.finding"]
    assert (finding.title, finding.payload["rationale"]) == ("\U0001f52d cut ?", "cut ?")
    assert (await rig.scout.scan(enabled=True, force=True))["new_findings"] == 0
