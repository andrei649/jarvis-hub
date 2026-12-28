"""H408: the points where a hook of the owner's runs that were missing, his consent, and what a hook that breaks can not do.

One booted hub (``tests/support/lifecycle_hub.py``): a request waits for the owner, a job runs, a conversation
is compressed, somebody reacts to a message. The hooks are real programs behind ``/api/hooks`` and their cards.
``test_h622_gateway_event_matrix.py`` crashes, hangs and lets answer a hook on every watched event, these too.
"""

from __future__ import annotations

import json
import time

import pytest

from agents.core.extensions.events import EXTENSION_EVENTS
from agents.core.hooks import store
from tests.support.lifecycle_hub import ACTIONS, DRIVERS, lifecycle_hub, until

POINTS = ["approval.waiting", "job.completed", "context.compacted", "reaction.changed"]


@pytest.fixture(scope="module")
def booted(tmp_path_factory):
    with lifecycle_hub(tmp_path_factory.mktemp("h408")) as made:
        yield made


@pytest.fixture
def hub(booted):
    yield booted
    booted.clear()


def happens(hub) -> dict:
    return {event: ACTIONS[DRIVERS[event]](hub) for event in POINTS}


@pytest.fixture(scope="module")
def usual(booted):
    return happens(booted)


def ended(hook) -> list[dict]:
    return [line["stdin"] for line in hook.told() if line["at"] == "end"]


# ── consent ──────────────────────────────────────────────────────────────────

def test_a_new_point_runs_a_program_only_after_a_person_accepted_its_card(hub, usual):
    hooks = hub.watch_all(POINTS, program=lambda event: f"consent-{event}", accept=False)
    assert happens(hub) == usual
    hub.settle()
    for event, hook in hooks.items():
        assert not hook.out.exists() and hub.runs(hook.id) == [], f"{event}: it ran before anybody agreed"
        assert hub.row(hook.id)["status"] == "pending"
    refused, *accepted = hooks.values()
    said = hub.client.post(f"/autonomy/tasks/{refused.task}/decision", json={"action": "reject"})
    assert said.status_code == 200, said.text
    for hook in accepted:
        hub.accept(hook.task)

    def on():
        hub.client.portal.call(hub.orch.autonomy.tick)
        return all(store.get(hook.id)["status"] == "active" for hook in accepted)

    until(on)
    happens(hub)
    hub.settle()
    assert not refused.out.exists() and hub.runs(refused.id) == []
    for hook in accepted:
        body = ended(hook)[-1]
        assert body["event"] == body["hook_event_name"] or body["hook_event_name"] == "gateway_platform_event"
        assert set(body["extra"]) == set(store.EVENTS[hook.event]["fields"]) - {"session_id"}
        assert "private" not in json.dumps(body["extra"])


def test_a_program_that_changed_after_the_yes_does_not_run_at_a_new_point(hub, usual):
    hooks = hub.watch_all(POINTS, program=lambda event: f"changed-{event}")
    text = hub.script.read_text(encoding="utf-8")
    try:
        hub.script.write_text(text + "\n# one line more\n", encoding="utf-8")
        assert happens(hub) == usual
        hub.settle()
        for hook in hooks.values():
            assert not hook.out.exists()
            assert {run["reason"] for run in hub.runs(hook.id)} == {"changed_since_approval"}
    finally:
        hub.script.write_text(text, encoding="utf-8")


# ── what a hook that breaks can not do ───────────────────────────────────────

@pytest.mark.parametrize("mode, outcomes", [
    ("print \\ud800 " + "x" * 9_000, {"failed"}), ("print [1, 2", {"failed"}), ("no", {"failed"}), ("sleep 0.4", {"ok"})])
def test_nothing_a_hook_prints_or_does_changes_what_it_watches(hub, usual, mode, outcomes):
    hooks = hub.watch_all(POINTS, program=lambda event: f"breaks-{event}", mode=mode)
    started = time.monotonic()
    assert happens(hub) == usual
    assert time.monotonic() - started < 10, "the hub waited for it"
    hub.settle()
    for event, hook in hooks.items():
        runs = hub.runs(hook.id)
        assert runs and {run["outcome"] for run in runs} == outcomes, event
        assert not any(run["blocked"] for run in runs)


def test_a_hook_list_that_cannot_be_read_and_a_full_line_change_nothing_and_are_counted(hub, usual, monkeypatch):
    from agents.core.hooks import runner

    hook = hub.watch("reaction.changed", program="slow", mode="sleep 0.2")
    before = runner.status()["dropped_observations"]
    monkeypatch.setattr(runner._LANES, "each", 2)
    for number in range(6):
        hub.react("\N{THUMBS UP SIGN}", message=100 + number)
    hub.settle()
    assert len(ended(hook)) == 2 and runner.status()["dropped_observations"] == before + 4
    assert hub.row(hook.id)["dropped"] == 4
    path = store._store_path()
    kept = path.read_bytes()
    try:
        path.write_text("{ not json", encoding="utf-8")
        assert {event: ACTIONS[DRIVERS[event]](hub) for event in POINTS if event != "context.compacted"} == {
            event: answer for event, answer in usual.items() if event != "context.compacted"}
    finally:
        path.write_bytes(kept)


# ── what each says ───────────────────────────────────────────────────────────

@pytest.fixture
def told(hub, monkeypatch):
    seen = []
    monkeypatch.setattr(EXTENSION_EVENTS, "emit", lambda event, **fields: seen.append((event, fields)))
    return lambda event: [fields for name, fields in seen if name == event]


def test_only_a_request_that_waits_for_the_owner_is_told(hub, told, monkeypatch):
    async def goes(tier, level, kind="example.request"):
        hub.orch.loop_detector.reset()
        return hub.orch.autonomy.govern_enqueue("jarvis", kind, "A title", {}, risk_tier=tier, autonomy_level=level)

    waits = hub.client.portal.call(goes, 3, "ask")
    assert told("approval.waiting") == [{"task_id": waits, "kind": "example.request", "agent_id": "jarvis", "risk_tier": 3}]
    monkeypatch.setattr(hub.orch.autonomy, "_mediation_kernel", None)        # it asks about a kind it does not know
    monkeypatch.setattr(hub.orch.autonomy.policy, "mode", "auto")
    runs = hub.client.portal.call(goes, 1, "act", "draft.note")
    assert str(hub.orch.autonomy_queue.get(runs).status) == "approved" and len(told("approval.waiting")) == 1
    # Taken back before it ran, it waits now, and that is told.
    monkeypatch.setattr(hub.orch.autonomy.policy, "mode", "off")
    hub.client.portal.call(hub.orch.autonomy.tick)
    assert [row["task_id"] for row in told("approval.waiting")] == [waits, runs]


def test_a_job_that_fails_is_told_as_failed_and_one_that_is_skipped_is_not_told(hub, told, monkeypatch):
    jobs = hub.orch.jobs
    job = jobs.create(name="Fails", schedule_text="every day at 9", action={"type": "remind", "message": "a private word"})

    async def broken(*_a, **_k):
        raise RuntimeError("a private reason")

    monkeypatch.setattr(jobs, "_execute", broken)
    try:
        run = hub.client.portal.call(lambda: jobs.fire(job.id, force=True))
        jobs.store.update(job.id, enabled=False)
        assert hub.client.portal.call(lambda: jobs.fire(job.id)).status == "skipped"
    finally:
        jobs.store.delete(job.id)
    (fields,) = told("job.completed")
    assert (fields["job_id"], fields["run_id"], fields["status"]) == (job.id, run.id, "failed")
    assert type(fields["duration_ms"]) is int and "private" not in json.dumps(fields)


def test_a_run_that_a_killed_hub_left_behind_is_told_as_unknown_once(hub, told):
    jobs = hub.orch.jobs
    job = jobs.create(name="Cut off", schedule_text="every day at 9", action={"type": "remind", "message": "x"})

    async def starts_again():
        jobs.store.recover_interrupted_direct()             # what every start of the hub does first

    try:
        left = jobs.store.start_direct_run(job.id, "2026-12-01T09:00:00+00:00")
        assert told("job.completed") == []
        hub.client.portal.call(starts_again)
        hub.client.portal.call(starts_again)
    finally:
        jobs.store.delete(job.id)
    # Nobody knows when it stopped, so no time is told.
    assert told("job.completed") == [{"job_id": job.id, "run_id": left.id, "status": "unknown", "duration_ms": None}]


def test_a_script_job_is_told_when_its_run_ends_and_not_while_it_waits(hub, told, monkeypatch):
    runtime = hub.orch.jobs._script_runtime
    store_ = hub.orch.jobs.store
    job = hub.orch.jobs.create(name="Script", schedule_text="every day at 9", action={"type": "remind", "message": "x"})
    try:
        run_id = runtime.attempts.reserve(job, "2026-12-01T09:00:00+00:00")
        assert told("job.completed") == []
        row = runtime.row(run_id)
        assert runtime.finish(row) is True and runtime.finish(row) is False
    finally:
        store_.delete(job.id)
    (fields,) = told("job.completed")
    assert (fields["run_id"], fields["status"]) == (run_id, "ok") and fields["duration_ms"] > 0


def test_compressing_a_conversation_is_told_with_numbers_and_no_word_of_it(hub, told):
    assert hub.compress() is True
    until(lambda: told("context.compacted"))
    fields = told("context.compacted")[-1]
    assert fields["kind"] == "command" and fields["messages_left_out"] > 0 and fields["method"] and fields["session_id"]
    assert "boat" not in json.dumps(fields)
