"""Only an explicit decision can turn a reviewed template into a scheduled job."""
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from agents.core.autonomy.jobs import JobCreateReplay, JobRunner, JobStore, run_at


def runner(path, zone="UTC"):
    result = JobRunner(JobStore(path), orch=SimpleNamespace(), scheduler=lambda: None, quiet=lambda: False)
    result._pinned_timezone = ZoneInfo(zone)
    return result


def test_pending_template_survives_reopen_and_never_queues_an_immediate_model_turn(tmp_path):
    path = tmp_path / "jobs.db"
    first = runner(path)
    params = {"agent": "jarvis", "prompt": "Summarize", "schedule_text": "every 2 hours"}
    try:
        proposal = first.propose("ask_agent", params, agent="friday")
        assert first.propose("ask_agent", dict(reversed(list(params.items()))), agent="friday") == proposal
        assert first.store.list() == []
    finally:
        first.store.close()
    second = runner(path)
    try:
        assert second.store.proposals.list() == [proposal]
        job, receipt, _ = second.accept_proposal(proposal["id"])
        assert receipt is None and not second.store.dispatch.outstanding()
        assert job.action == proposal["action"] == {
            "type": "ask", "agent": "jarvis", "prompt": "Summarize",
        }
        assert job.options["deliver"] == []
    finally:
        second.store.close()


def test_review_changes_by_name_or_id_and_replay_after_restart(tmp_path):
    path = tmp_path / "jobs.db"
    owner = runner(path)
    try:
        job = owner.store.create(name="Lunch", schedule_text="every day at 12",
                                 action={"type": "remind", "message": "Read"}, options={"deliver": []})
        pause = owner.propose_change("pause", "lunch", {}, agent="friday")
        assert pause["before"]["runnable"] and owner.store.get(job.id).runnable
        paused, op, replay = owner.apply_change(pause["id"], "pause")
        assert (paused.runnable, op, replay) == (False, "pause", False)
        edit = owner.propose_change("edit", job.id, {"name": "Break", "message": "Walk",
                                    "schedule_text": "in 2 hours"}, agent="friday")
        assert edit["before"]["name"] == "Lunch" and edit["before"]["action"]["message"] == "Read"
        assert edit["action"]["message"] == "Walk"
        assert owner.store.get(job.id).name == "Lunch"
        with pytest.raises(KeyError):
            owner.accept_proposal(edit["id"])
        changed, op, replay = owner.apply_change(edit["id"], "edit")
        assert (changed.name, op, replay) == ("Break", "edit", False)
        assert changed.id == job.id and changed.cron == edit["cron"]
        assert changed.action["message"] == "Walk" and not changed.runnable
        assert changed.options["deliver"] == [] and not owner.store.dispatch.outstanding()
        owner.resume(job.id)
    finally:
        owner.store.close()
    reopened = runner(path)
    try:
        assert reopened.apply_change(pause["id"], "pause")[2]
        assert reopened.apply_change(edit["id"], "edit")[2]
        assert reopened.store.get(job.id).runnable
        assert len(reopened.store.list()) == 1
        assert not reopened.store.proposals.list()
    finally:
        reopened.store.close()


def test_reject_ambiguous_names_and_unreviewable_changes(tmp_path):
    owner = runner(tmp_path / "jobs.db")
    try:
        for _ in range(2):
            job = owner.store.create(name="Lunch", schedule_text="every day at 12",
                                     action={"type": "remind", "message": "Read"})
        with pytest.raises(ValueError, match="ID"):
            owner.propose_change("pause", "Lunch", {}, agent="jarvis")
        for op, patch in [("resume", {}), ("remove", {"message": "x"}), ("start", {}), ("pause", {"message": "x"}), ("edit", {}),
                          ("edit", {"prompt": "x"}), ("edit", {"deliver": ["telegram"]}),
                          ("edit", {"name": "Lunch"}), ("edit", {"schedule_text": None})]:
            with pytest.raises(ValueError):
                owner.propose_change(op, job.id, patch, agent="jarvis")
        assert not owner.store.proposals.list()
        pause = owner.propose_change("pause", job.id, {}, agent="jarvis")
        assert pause["job_id"] == job.id and pause["before"]["delivery"] == ["telegram"]
        owner.store.update(job.id, action={**job.action, "media_ids": ["attachment"]})
        with pytest.raises(ValueError, match="attachments"):
            owner.propose_change("edit", job.id, {"message": "Other"}, agent="jarvis")
    finally:
        owner.store.close()


def test_lost_scheduler_setup_never_reapplies_the_decision(tmp_path, monkeypatch):
    owner = runner(tmp_path / "jobs.db")
    try:
        job = owner.store.create(name="Lunch", schedule_text="every day at 12",
                                 action={"type": "remind", "message": "Read"})
        edit = owner.propose_change("edit", job.id, {"name": "Walk"}, agent="friday")

        def interrupted(_job):
            raise RuntimeError("scheduler interrupted")

        monkeypatch.setattr(owner, "register", interrupted)
        with pytest.raises(ValueError, match="saved but scheduler setup is unconfirmed"):
            owner.apply_change(edit["id"], "edit")
        assert owner.store.get(job.id).name == "Walk"
        owner.store.edit(job.id, name="Later")
        with pytest.raises(ValueError, match="unconfirmed"):
            owner.apply_change(edit["id"], "edit")
        assert owner.store.get(job.id).name == "Later"
    finally:
        owner.store.close()


def test_two_connections_apply_one_reviewed_edit_once(tmp_path, monkeypatch):
    path = tmp_path / "jobs.db"
    a, b = runner(path), runner(path)
    try:
        job = a.store.create(name="Lunch", schedule_text="every day at 12",
                             action={"type": "remind", "message": "Read"})
        edit = a.propose_change("edit", job.id, {"name": "Walk"}, agent="friday")
        original = a.store.edit

        def another_window_first(*args, **kwargs):
            assert not b.apply_change(edit["id"], "edit")[2]
            b.edit(job.id, name="Changed again")
            return original(*args, **kwargs)

        monkeypatch.setattr(a.store, "edit", another_window_first)
        current, operation, replay = a.apply_change(edit["id"], "edit")
        assert replay and operation == "edit" and current.name == "Changed again"
        assert a.store.get(job.id).name == current.name
    finally:
        a.store.close()
        b.store.close()


@pytest.mark.parametrize("operation", ["pause", "edit"])
def test_concurrent_change_refuses_stale_review_inside_transaction(tmp_path, operation):
    path = tmp_path / "jobs.db"
    a, b = runner(path), runner(path)
    try:
        job = a.store.create(name="Read", schedule_text="every day at 7",
                             action={"type": "ask", "agent": "jarvis", "prompt": "Read notes"},
                             options={"deliver": []})
        patch = {"prompt": "Read more"} if operation == "edit" else {}
        p = a.propose_change(operation, job.id, patch, agent="friday")
        b.edit(job.id, options={"deliver": ["telegram"]})
        with pytest.raises(ValueError, match="changed"):
            a.apply_change(p["id"], operation)
        current = a.store.get(job.id)
        assert current.runnable and current.action == job.action
        assert a.store.proposals.dismiss(p["id"])
        fresh = a.propose_change(operation, job.id, patch, agent="friday")
        a._pinned_timezone = ZoneInfo("Europe/Bucharest")
        with pytest.raises(ValueError, match="zone"):
            a.apply_change(fresh["id"], operation)
        a._pinned_timezone = ZoneInfo("UTC")
        b.store.update(job.id, last_summary="ordinary progress")
        changed, _, _ = a.apply_change(fresh["id"], operation)
        assert changed.options["deliver"] == ["telegram"]
        assert changed.last_summary == "ordinary progress"
        if operation == "edit":
            assert changed.action == {**job.action, "prompt": "Read more"}
    finally:
        a.store.close()
        b.store.close()


@pytest.mark.asyncio
async def test_reviewed_agent_must_still_exist_at_approval_and_at_execution(tmp_path):
    owner = runner(tmp_path / "jobs.db")
    owner._orch.agents = {"jarvis": object()}
    try:
        proposal = owner.propose("ask_agent", {"agent": "friday", "prompt": "Summarize"}, agent="jarvis")
        with pytest.raises(ValueError, match="friday"):
            owner.accept_proposal(proposal["id"])
        owner._orch.agents["friday"] = object()
        job, _, _ = owner.accept_proposal(proposal["id"])
        del owner._orch.agents["friday"]
        with pytest.raises(ValueError, match="friday"):
            await owner._ask(job, job.action)
    finally:
        owner.store.close()


def test_refused_creation_restores_the_pending_decision(tmp_path, monkeypatch):
    from agents.core.autonomy import jobs

    owner = runner(tmp_path / "jobs.db")
    try:
        proposal = owner.propose("reminder", {"message": "Read"}, agent="jarvis")
        monkeypatch.setattr(jobs, "MAX_JOBS", 0)
        with pytest.raises(ValueError, match="store holds"):
            owner.accept_proposal(proposal["id"])
        assert owner.store.proposals.list() == [proposal]
        assert not owner.store.list()
    finally:
        owner.store.close()


def test_expired_proposal_stays_dismissible_in_its_own_profile(tmp_path, monkeypatch):
    from agents.core.autonomy import jobs

    owner = runner(tmp_path / "jobs.db")
    try:
        proposal = owner.propose("reminder", {"schedule_text": "in 2 hours", "message": "Read"}, agent="jarvis")
        with monkeypatch.context() as other:
            other.setattr(owner.store, "profile", "other")
            assert not owner.store.proposals.list()
            assert not owner.store.proposals.dismiss(proposal["id"])
            with pytest.raises(KeyError):
                owner.accept_proposal(proposal["id"])
        resolve = jobs.resolve_schedule
        later = run_at(proposal["cron"]) + timedelta(minutes=1)
        monkeypatch.setattr(jobs, "resolve_schedule", lambda text, **kw: resolve(text, now=later, **kw))
        with pytest.raises(ValueError):
            owner.accept_proposal(proposal["id"])
        assert not owner.store.list()
        assert owner.store.proposals.dismiss(proposal["id"])
    finally:
        owner.store.close()


def test_relative_proposal_keeps_its_instant_and_refuses_a_changed_zone(tmp_path):
    owner = runner(tmp_path / "jobs.db", "Europe/Bucharest")
    try:
        proposal = owner.propose("reminder", {"schedule_text": "peste 2 ore", "message": "Read"}, agent="jarvis")
        assert abs((run_at(proposal["cron"]) - datetime.now(UTC) - timedelta(hours=2)).total_seconds()) < 30
        owner._pinned_timezone = ZoneInfo("UTC")
        with pytest.raises(ValueError, match="zone"):
            owner.accept_proposal(proposal["id"])
        assert not owner.store.list()
        owner._pinned_timezone = ZoneInfo("Europe/Bucharest")
        job, _, _ = owner.accept_proposal(proposal["id"])
        assert job.cron == proposal["cron"] and job.schedule_text == run_at(job.cron).isoformat()
    finally:
        owner.store.close()


def test_refuse_arbitrary_actions_and_bound_pending_proposals(tmp_path, monkeypatch):
    from agents.core.autonomy import jobs_proposals

    owner = runner(tmp_path / "jobs.db")
    monkeypatch.setattr(jobs_proposals, "MAX_PENDING", 1)
    try:
        for blueprint, params in [
            ("unknown", {}), ("reminder", {"message": "x", "script": "x"}),
            ("habit_reminder", {"habit": None}),
            ("reminder", {"message": "x", "schedule_text": "every minute"}),
            ("reminder", {"message": ""}),
        ]:
            with pytest.raises(ValueError):
                owner.propose(blueprint, params, agent="jarvis")
        proposal = owner.propose("habit_reminder", {"habit": "Walk"}, agent="jarvis")
        assert owner.propose("habit_reminder", {"habit": "Walk"}, agent="jarvis") == proposal
        with pytest.raises(ValueError, match="pending"):
            owner.propose("morning_brief", {}, agent="jarvis")
        assert owner.store.proposals.dismiss(proposal["id"])
        owner.propose("morning_brief", {}, agent="jarvis")
        assert not owner.store.list()
    finally:
        owner.store.close()


@pytest.mark.parametrize("dismiss", [False, True])
def test_two_reviewers_cannot_schedule_twice_or_undo_a_dismissal(tmp_path, dismiss):
    path = tmp_path / "jobs.db"
    a, b = runner(path), runner(path)
    proposal = a.propose("reminder", {"message": "Read"}, agent="jarvis")
    barrier = threading.Barrier(2)

    def decide(owner, reject):
        barrier.wait(timeout=10)
        if reject:
            return "dismissed" if owner.store.proposals.dismiss(proposal["id"]) else "stale"
        try:
            owner.accept_proposal(proposal["id"])
            return "accepted"
        except (KeyError, JobCreateReplay):
            return "stale"

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(decide, (a, b), (False, dismiss)))
        assert outcomes.count("stale") == 1
        assert len(a.store.list()) == outcomes.count("accepted")
        assert not b.store.proposals.list()
    finally:
        a.store.close()
        b.store.close()
