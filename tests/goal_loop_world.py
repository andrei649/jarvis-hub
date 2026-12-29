"""One goal worked through the shipped chain, for the H462/H463/H593 tests.

Everything between the owner's words and the run's verdict is the product's own: the
``/goal`` command, the Action Kernel, the signed queue, the owner's decision, the worker,
the coordinator's executor (the governed local terminal included), the work-run ledger and
the company runtime the scheduler sweeps. Only the model is a stand-in: ``work`` is called
where the hub would ask a model to do an approved step.
"""

from __future__ import annotations

import re

import pytest

from agents.core.autonomy.company_runtime import build_company_runtime
from agents.core.autonomy.queue import TaskStatus
from agents.core.autonomy.schedule_runtime import ScheduleConfig
from agents.core.autonomy.work_runs import WorkRunLedger
from agents.core.commands import Principal

OWNER = Principal(channel="telegram", sender="42", admin=True)


class GoalWorld:
    def __init__(self, governed, tmp_path):
        self.orch, self.queue, self.worker, self.ledger, _calls = governed
        self.files = tmp_path / "files"
        self.scripts = tmp_path / "home" / "scripts"
        self.prompts: list[str] = []
        self.work = lambda prompt: "done"

        async def process(prompt, **_kwargs):
            self.prompts.append(prompt)
            return self.work(prompt) or "done"

        self.orch.process = process
        self.run_id = ""
        self.rebuild()

    def rebuild(self):
        """A new runtime over the same records, as after a restart."""
        self.runtime = build_company_runtime(
            self.orch, use_default_graders=True,
            config=ScheduleConfig(enabled=True, interval_seconds=1e-6), sweep_seconds=1e-6)

    def restart(self):
        path = self.ledger.path
        self.ledger.close()
        self.ledger = self.orch.work_runs = WorkRunLedger(path)
        self.rebuild()

    async def say(self, text):
        return (await self.orch.commands.dispatch(text, orch=self.orch, principal=OWNER)).reply

    async def open(self, text):
        """Propose, accept the card, and open the run. Returns the card as it was shown."""
        reply = await self.say(f"/goal {text}")
        found = re.search(r"as task (\d+)", reply)
        assert found, reply
        self.card_id = int(found.group(1))
        assert (await self.decide(self.card_id))["status"] == "ok"
        self.run_id = self.queue.get(self.card_id).result["run_id"]
        return reply

    async def decide(self, task_id, action="accept"):
        await self.worker.apply_decision(task_id, action, decided_by="owner-42")
        if action == "accept":
            await self.worker.tick(task_id=task_id)
        return self.queue.get(task_id).result

    @property
    def run(self):
        return self.ledger.get(self.run_id)

    def steps(self):
        return self.ledger.steps(self.run_id)

    async def sweep(self):
        assert (await self.runtime.sweep())["ok"] is True
        return self.run.status

    async def go(self, *, decide=lambda task: "accept", sweeps=40):
        """Sweep until the run settles, the owner answering each ask at once."""
        for _ in range(sweeps):
            await self.sweep()
            if self.run.terminal:
                break
            for step in self.steps():
                task = self.queue.get(step.task_id) if step.task_id else None
                if task is not None and task.status == TaskStatus.BLOCKED:
                    await self.decide(task.id, decide(task))
        return self.run.status

    async def until_unmet(self, sweeps=20):
        """Sweep and approve until the run closes its first attempt."""
        for _ in range(sweeps):
            await self.sweep()
            if self.ledger.unmet_attempts(self.run_id):
                return
            for step in self.steps():
                if self.queue.get(step.task_id).status == TaskStatus.BLOCKED:
                    await self.decide(step.task_id)
        raise AssertionError(f"no attempt was closed; the run is {self.run.status}")

    def verdict(self, role="verifier"):
        return next((v for v in self.ledger.verdicts(self.run_id) if v.role == role), None)


@pytest.fixture
def goal_world(tmp_path, monkeypatch, request):
    (tmp_path / "files").mkdir()
    (tmp_path / "home" / "scripts").mkdir(parents=True)
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(tmp_path / "files"))
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_ROOTS", str(tmp_path / "files"))
    monkeypatch.setenv("JARVIS_TERMINAL_TARGETS", "1")
    monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "1")
    world = GoalWorld(request.getfixturevalue("governed"), tmp_path)
    yield world
    world.ledger.close()
