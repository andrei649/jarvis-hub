"""H319 — the agent schedules its own work: every action it can ask for on a job waits for
the owner, does exactly what was reviewed once, and delivers where the job says.

The model asks through the real ``propose_job`` tool, the owner decides through the real
route, and the runner, its store, its queue and its delivery are the hub's own. The clock
trigger and Telegram are the only stand-ins.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.core import estop, safe_mode
from agents.core.autonomy.jobs import JobRunner, JobStore
from agents.core.job_proposal_tool import register_job_proposal_tool
from agents.core.routers import jobs as route
from agents.core.routers._deps import admin_guard
from agents.core.tool_rpc import ToolRPCServer
from tests.test_job_proposal_tool import call
from tests.test_jobs_routes import _Scheduler, _Telegram


class Hub:
    def __init__(self, path):
        self.path, self.telegram, self.server = path, _Telegram(), None
        self.start()

    def start(self):
        """Start the hub, or restart it: a new store, queue and scheduler over the same file."""
        if self.server is not None:
            self.jobs.store.close()
        self.scheduler = _Scheduler()
        orch = SimpleNamespace(
            channels={"telegram": self.telegram}, agents={"friday": object(), "jarvis": object()},
            get_setting=lambda key, default=None: "5" if key == "autonomy.owner_chat_id" else default)
        self.jobs = orch.jobs = JobRunner(JobStore(self.path), orch=orch, scheduler=lambda: self.scheduler,
                                          quiet=lambda: False)
        self.jobs.register_all()
        self.server = ToolRPCServer(enqueue=lambda *a, **k: 1)
        register_job_proposal_tool(self.server, runner=lambda: self.jobs)

    def ask(self, **args):
        """The model's tool call in an owner turn; the pending proposal the owner then sees."""
        answer = asyncio.run(call(self.server, args))
        assert answer["ok"] is True, answer
        shown = self.client.get("/api/jobs").json()
        # Where a page that predates the last three never looks: it would offer them as a new job.
        key = {None: "proposals", "edit": "change_proposals", "pause": "change_proposals"}.get(
            args.get("operation"), "operation_proposals")
        return next(row for row in shown[key] if row["id"] == answer["proposal"]["id"])

    def decide(self, proposal, decision=None):
        reply = self.client.post(f"/api/jobs/proposals/{proposal['id']}",
                                 json={"decision": decision or proposal["operation"]})
        return reply.status_code, reply.json()

    def drain(self):
        asyncio.run(self.jobs.drain_manual())

    def armed(self, job_id):
        return f"job-{job_id}" in self.scheduler.jobs


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(estop, "check_paused", lambda component, logger: False)
    hub = Hub(tmp_path / "jobs.db")
    monkeypatch.setattr(route, "_runner", lambda: hub.jobs)
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[admin_guard] = lambda: None
    with TestClient(app) as hub.client:
        yield hub
    hub.jobs.store.close()


@pytest.fixture
def job(hub):
    """A reminder the agent proposed, the owner accepted and pointed at Telegram."""
    asked = hub.ask(blueprint="reminder", params={"message": "Stretch", "schedule_text": "every day at 9"})
    assert hub.jobs.store.list() == [] and not any(key.startswith("job-") for key in hub.scheduler.jobs)
    code, reply = hub.decide(asked, "accept")
    assert code == 201 and hub.armed(reply["job"]["id"])
    changed = hub.client.patch(f"/api/jobs/{reply['job']['id']}", json={"options": {"deliver": ["telegram"]}})
    assert changed.status_code == 200, changed.text
    return hub.jobs.store.get(reply["job"]["id"])


def test_a_run_the_agent_asked_for_delivers_once_after_the_owner_says_so(hub, job):
    asked = hub.ask(operation="run", job=job.name)
    hub.drain()
    assert hub.telegram.sent == [] and not hub.jobs.store.dispatch.outstanding()
    assert hub.decide(asked)[1]["operation"] == "run"
    hub.start()                                     # the hub stops between the decision and the run
    assert hub.telegram.sent == []
    code, again = hub.decide(asked)                 # a second window, or a retry after a lost reply
    assert code == 200 and again["replayed"] is True
    hub.drain()
    hub.drain()
    assert [(chat, "Stretch" in text) for text, chat in hub.telegram.sent] == [(5, True)]
    runs, _next = hub.jobs.store.runs_page(limit=10, job_id=job.id)
    assert [run.status for run in runs] == ["ok"]


def test_a_paused_job_is_resumed_and_then_removed_only_by_the_owners_decision(hub, job):
    pause = hub.ask(operation="pause", job=job.id)
    assert hub.armed(job.id)
    assert hub.decide(pause)[0] == 200 and not hub.armed(job.id)

    resume = hub.ask(operation="resume", job=job.id)
    assert resume["before"]["paused_reason"] and hub.jobs.store.get(job.id).paused_reason
    hub.start()
    assert not hub.armed(job.id)
    code, reply = hub.decide(resume)
    assert code == 200 and reply["job"]["paused_reason"] is None and hub.armed(job.id)

    remove = hub.ask(operation="remove", job=job.id)
    assert hub.jobs.store.get(job.id) is not None and hub.armed(job.id)
    assert hub.decide(remove) == (200, {"ok": True, "operation": "remove", "replayed": False, "job": None})
    assert hub.jobs.store.list() == [] and not hub.armed(job.id)
    hub.start()
    assert not hub.armed(job.id) and hub.jobs.store.proposals.list() == []
    assert hub.decide(remove)[1]["replayed"] is True
    assert hub.telegram.sent == []


@pytest.mark.parametrize("operation", ["resume", "remove", "run"])
def test_a_job_changed_after_the_review_is_left_as_it_is(hub, job, operation):
    if operation == "resume":
        hub.jobs.pause(job.id, "paused by the owner")
    asked = hub.ask(operation=operation, job=job.id)
    hub.jobs.edit(job.id, action={"type": "remind", "message": "Something else"})
    before = hub.jobs.store.get(job.id)
    code, reply = hub.decide(asked)
    assert code == 409 and "The job changed" in reply["detail"]
    assert hub.jobs.store.get(job.id) == before
    hub.drain()
    assert hub.telegram.sent == []
    assert hub.decide(asked, "dismiss")[0] == 200


def test_what_the_agent_may_ask_for_is_bounded(hub, job):
    def refused(**args):
        answer = asyncio.run(call(hub.server, args))
        assert answer["ok"] is False
        return answer.get("detail") or answer["reason"]

    assert "Not paused" in refused(operation="resume", job=job.id)
    assert refused(operation="run", job=job.id, changes={"message": "x"}) == "job_proposal_bad_args"
    assert refused(operation="acknowledge", job=job.id) == "job_proposal_bad_args"
    assert "No unique match" in refused(operation="remove", job="Nothing like it")
    assert hub.jobs.store.proposals.list() == []
    asked = hub.ask(operation="remove", job=job.id)
    assert hub.decide(asked, "run")[0] == 409           # one decision does not serve another
    assert hub.jobs.store.get(job.id) is not None


def test_a_job_with_no_attempts_left_is_refused_before_the_owner_is_asked(hub):
    asked = hub.ask(blueprint="reminder", params={"message": "Once", "schedule_text": "in 5 minutes"})
    once = hub.decide(asked, "accept")[1]["job"]["id"]
    assert hub.decide(hub.ask(operation="run", job=once))[0] == 200
    hub.drain()
    assert not hub.jobs.store.get(once).has_attempt
    for operation in ("run", "resume"):
        if operation == "resume":
            hub.jobs.pause(once, "paused by the owner")
        answer = asyncio.run(call(hub.server, {"operation": operation, "job": once}))
        assert answer["ok"] is False and "no attempts left" in answer["detail"]
    assert hub.jobs.store.proposals.list() == []


def test_a_run_that_cannot_start_says_so_and_is_not_queued_later(hub, job, monkeypatch):
    asked = hub.ask(operation="run", job=job.id)
    monkeypatch.setattr(safe_mode, "enabled", lambda: True)
    code, reply = hub.decide(asked)
    assert code == 409 and "safe mode" in reply["detail"]
    monkeypatch.undo()
    monkeypatch.setattr(route, "_runner", lambda: hub.jobs)
    assert not hub.jobs.store.dispatch.outstanding() and hub.jobs.store.proposals.list() == [asked]

    def interrupted(*_args, **_kwargs):
        raise RuntimeError("the hub stopped here")

    monkeypatch.setattr(hub.jobs, "request_run", interrupted)
    for _attempt in range(2):
        code, reply = hub.decide(asked)
        assert code == 409 and "The run was not confirmed" in reply["detail"]
    hub.start()
    hub.drain()
    assert hub.telegram.sent == []
