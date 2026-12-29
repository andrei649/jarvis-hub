"""GAP-0: a person's yes to something Nerva offers stops the activation clock and is a signed
audit line wherever it is given, and the first-run window tells the truth when a job cannot run.

The routes are driven through the mounted app and the chat commands through the channel
handler, on the small hub of ``test_h458_blueprints``. The window on a real hub with an empty
data folder is in ``test_first_run_command_center.py``.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

from agents.core import estop, first_action, safe_mode
from agents.core.autonomy.queue import TaskQueue
from agents.core.security.anchor import IntentLog
from tests.test_h458_blueprints import ADMIN, _decide, _say, _suggested, hub  # noqa: F401

FIRST_YES = "/api/onboarding/first-yes"


@pytest.fixture
def owner(hub, tmp_path, monkeypatch):  # noqa: F811
    """The small hub with its own clock (started 100 s ago), audit log and task list."""
    clock = tmp_path / "activation.json"
    monkeypatch.setattr(first_action, "store_path", lambda path=None: clock)
    first_action.mark_installed(now=first_action.time.time() - 100)
    monkeypatch.setattr(estop, "sentinel_path", lambda: tmp_path / "estop")
    hub.orch.intent_log = IntentLog(tmp_path / "intent.json", secret_key="made-up")
    hub.orch.autonomy_queue = TaskQueue(tmp_path / "queue.db")
    hub.orch.autonomy_queue.initialize()
    hub.clock = clock
    yield hub
    hub.orch.autonomy_queue.close()


def _activated(hub):  # noqa: F811
    return json.loads(hub.clock.read_text(encoding="utf-8"))["activated"]


def _lines(hub):  # noqa: F811
    return [entry for entry in hub.orch.intent_log.list() if entry["action"].startswith("job.")]


def _offer(hub):  # noqa: F811
    return hub.client.get(FIRST_YES, headers=ADMIN).json()


def _answer(hub, **body):  # noqa: F811
    return hub.client.post(FIRST_YES, json=body, headers=ADMIN)


def _yes(hub):  # noqa: F811
    return _answer(hub, decision="accept", revision=_offer(hub)["offer"]["revision"])


async def _jobs_page(hub):  # noqa: F811
    _decide(hub, "habit_reminder", "accept", revision=_suggested(hub)["habit_reminder"]["revision"])


async def _chat(hub):  # noqa: F811
    await _say(hub.orch, "/suggestions accept habit_reminder")


async def _proposal(hub):  # noqa: F811
    made = hub.orch.jobs.propose("evening_retro", {}, agent="jarvis")
    hub.client.post(f"/api/jobs/proposals/{made['id']}", json={"decision": "accept"}, headers=ADMIN)


async def _change(hub):  # noqa: F811
    job = hub.orch.jobs.create(name="mine", schedule_text="every day at 9:00", action={"type": "brief", "kind": "evening"})
    made = hub.orch.jobs.propose_change("pause", job.id, {}, agent="jarvis")
    assert _activated(hub) is None, "a job the owner made on their own is no yes to an offer"
    hub.client.post(f"/api/jobs/proposals/{made['id']}", json={"decision": "pause"}, headers=ADMIN)


@pytest.mark.parametrize("surface", [_jobs_page, _chat, _proposal, _change])
@pytest.mark.asyncio
async def test_a_yes_to_an_offered_job_stops_the_clock_and_is_a_signed_audit_line(owner, surface):
    await surface(owner)
    activated = _activated(owner)
    assert activated["seconds"] == pytest.approx(100, abs=30) and activated["decided_by"] == "owner"
    [line] = _lines(owner)
    [job] = owner.orch.jobs.store.list()
    assert line["cause"] == f"job:{job.id}" and line["metadata"]["job"] == job.name
    assert owner.orch.intent_log.verify()["ok"] is True


@pytest.mark.asyncio
async def test_a_no_on_the_jobs_page_or_in_chat_leaves_the_clock_running(owner):
    _decide(owner, "habit_reminder", "dismiss")
    await _say(owner.orch, "/suggestions dismiss weekly_review")
    made = owner.orch.jobs.propose("evening_retro", {}, agent="jarvis")
    owner.client.post(f"/api/jobs/proposals/{made['id']}", json={"decision": "dismiss"}, headers=ADMIN)
    assert _activated(owner) is None and _lines(owner) == []


def test_the_window_says_why_nothing_can_run_and_a_yes_then_schedules_nothing(owner, monkeypatch):
    revision = _offer(owner)["offer"]["revision"]
    monkeypatch.setattr(estop, "is_engaged", lambda: True)
    assert "emergency stop" in _offer(owner)["blocked"]
    refused = _answer(owner, decision="accept", revision=revision)
    assert refused.status_code == 409 and "Nothing was scheduled" in refused.json()["error"]
    monkeypatch.setattr(estop, "is_engaged", lambda: False)
    monkeypatch.setattr(safe_mode, "enabled", lambda: True)
    assert "safe mode" in _offer(owner)["blocked"]
    assert _answer(owner, decision="accept", revision=revision).status_code == 409
    assert owner.orch.jobs.store.list() == [] and _activated(owner) is None
    monkeypatch.setattr(safe_mode, "enabled", lambda: False)
    assert _yes(owner).json()["run"]["status"] == "ok"


def test_the_yes_sends_nothing_even_when_telegram_is_connected(owner, monkeypatch):
    sent = []

    async def send(text, chat_id=None, **kwargs):
        sent.append(text)
        return True

    monkeypatch.setattr(owner.orch.channels["telegram"], "send", send, raising=False)
    monkeypatch.setattr(owner.orch.jobs, "_quiet", lambda: True)      # nor does it wait for the morning
    said = _yes(owner).json()
    assert said["run"]["status"] == "ok" and "Morning brief" in said["run"]["text"]
    assert sent == [] and owner.orch.jobs.store.held_count() == 0


def test_the_yes_runs_only_its_own_job_and_not_what_else_is_queued(owner):
    other = owner.orch.jobs.create(name="other", schedule_text="every day at 9:00",
                                   action={"type": "brief", "kind": "evening"}, options={"deliver": []})
    owner.orch.jobs.request_run(other.id)
    said = _yes(owner).json()
    assert said["job"]["id"] != other.id and said["run"]["status"] == "ok"
    assert owner.orch.jobs.store.runs(other.id) == []
    assert [row["job_id"] for row in owner.orch.jobs.store.dispatch.outstanding()] == [other.id]


def test_a_deleted_job_and_an_edited_audit_log_are_said_and_not_hidden(owner):
    said = _yes(owner).json()
    assert said["audit"]["verified"] is True
    owner.orch.intent_log._entries[0]["why"] = "rewritten"
    assert _offer(owner)["audit"]["verified"] is False
    owner.orch.jobs.delete(said["job"]["id"])
    after = _offer(owner)
    assert after["state"] == "accepted" and after["job"] is None and after["offer"] is None


def test_a_yes_that_cannot_be_written_down_still_stands_and_the_window_says_so(owner):
    owner.orch.intent_log = None
    owner.clock.unlink()
    owner.clock.mkdir()          # a clock that cannot be written
    said = _yes(owner)
    assert said.status_code == 200 and said.json()["run"]["status"] == "ok"
    assert said.json()["audit"] is None and said.json()["activation"]["activated"] is False


@pytest.mark.asyncio
async def test_a_blueprint_the_person_fills_in_alone_in_chat_is_no_yes_to_an_offer(owner):
    await _say(owner.orch, "/blueprint morning_brief")
    own = await _say(owner.orch, "/blueprint done")
    said = await _say(owner.orch, re.search(r"/suggestions accept \S+", own)[0])
    assert said.startswith("Scheduled ") and len(owner.orch.jobs.store.list()) == 1
    assert _activated(owner) is None and _lines(owner) == []


def test_the_window_finds_the_audit_line_of_the_same_brief_accepted_as_a_proposal(owner):
    made = owner.orch.jobs.propose("morning_brief", {}, agent="jarvis")
    owner.client.post(f"/api/jobs/proposals/{made['id']}", json={"decision": "accept"}, headers=ADMIN)
    [line] = _lines(owner)
    seen = _offer(owner)
    assert seen["state"] == "accepted" and seen["activation"]["activated"] is True
    assert (seen["audit"]["seq"], seen["audit"]["action"]) == (line["seq"], "job.proposal.accepted")
    assert seen["audit"]["verified"] is True


def test_a_job_the_person_scheduled_alone_is_shown_without_a_yes(owner):
    owner.client.post("/api/jobs", json={"blueprint": "morning_brief"}, headers=ADMIN)
    seen = _offer(owner)
    assert seen["state"] == "accepted" and seen["audit"] is None and _activated(owner) is None


@pytest.mark.parametrize("orch", [None, SimpleNamespace(jobs=None)])
def test_a_hub_without_jobs_says_that_nothing_can_be_offered(owner, monkeypatch, orch):
    from agents import web

    monkeypatch.setattr(web, "orch", orch)
    assert owner.client.get(FIRST_YES, headers=ADMIN).status_code == 503
    assert _answer(owner, decision="dismiss").status_code == 503


def test_no_personal_text_is_in_the_guest_readable_line(owner):
    from agents.core.autonomy import first_yes

    line = first_yes.first_action(owner.orch, FIRST_YES, started=True)
    assert line["ready"] is True and not re.search(r"[0-9a-f]{12}", json.dumps(line))
    owner.orch.jobs.store.close()                        # the saved jobs cannot be read
    broken = first_yes.first_action(owner.orch, FIRST_YES, started=True)
    assert broken["ready"] is False and broken["reason"]
